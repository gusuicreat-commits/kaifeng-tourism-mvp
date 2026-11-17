from concurrent.futures import ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from datetime import date
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.orm import Session

from bianliang.jobs.errors import InvalidPlannerInput, JobInterrupted, UnsupportedCapability
from bianliang.jobs.handlers import HandlerOutcome
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot
from bianliang.planner.contract import PlannerInput, PlannerResult
from bianliang.planning.facts import load_facts
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.planning.prepare import prepare, value
from bianliang.planning.review import meal_coverage, review
from bianliang.workspace.fact_gaps import record_gap
from bianliang.workspace.models import InterestSnapshot


def freeze_preparation(session: Session, ctx, prepared: dict) -> dict:
    snapshot = session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id)
    if snapshot.fact_snapshot:
        return deepcopy(snapshot.fact_snapshot)
    prepared = deepcopy(prepared)
    for gap in prepared["gaps"]:
        row = record_gap(
            session, ctx.job.trip_id, object_type=gap["object_type"], object_id=gap["object_id"],
            field=gap["field"], reason=gap["reason"], requirement=gap["requirement"],
            job_ref=str(ctx.job.job_id), input_ref=str(snapshot.input_snapshot_id), target_date=date.fromisoformat(gap["date"]),
        )
        gap["gap_id"] = str(row.gap_id)
    prepared["needs"] = [gap for gap in prepared["gaps"] if gap["kind"] == "user_info"]
    snapshot.fact_snapshot = prepared
    session.flush()
    return prepared


def prepare_snapshot(ctx, provider) -> dict:
    with ctx.sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id)
        if snapshot.fact_snapshot:
            return deepcopy(snapshot.fact_snapshot)
        interests = session.get(InterestSnapshot, snapshot.interest_snapshot_id)
        entries, groups = deepcopy(interests.entries), list(interests.participating_groups)
        facts = load_facts(session)
    document = ctx.input_snapshot.requirement_document
    day = date.fromisoformat(value(document, "dates")["start_date"])
    prepared = prepare(str(ctx.input_snapshot.input_snapshot_id), entries, document, groups, day, facts, provider)
    return ctx.checkpoint(lambda session: freeze_preparation(session, ctx, prepared))


def call_engine(ctx, engine, problem):
    # Keep the independent engine's callable contract free of worker/database callbacks.
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(engine, problem)
        while True:
            try:
                return PlannerResult.model_validate(future.result(timeout=ctx.heartbeat_interval))
            except TimeoutError:
                if future.done():
                    raise
                if ctx.should_stop():
                    raise JobInterrupted()
                ctx.heartbeat()


def interest_outcomes(snapshot, result):
    activities = {a["activity_id"]: a for a in snapshot["activities"]}
    selected = {item for row in result.schedule or [] if row.activity_id in activities
                for item in activities[row.activity_id]["satisfies_items"]}
    outcomes = []
    for entry in snapshot["entries"]:
        item = entry["item_id"]
        previous = snapshot["outcomes"].get(item)
        if item in selected:
            outcome = {"status": "scheduled", "reason": "selected"}
        elif entry["priority"] == "backup":
            outcome = {"status": "backup_not_used", "reason": "backup_not_used"}
        elif previous:
            outcome = previous
        elif result.status == "proven_conflict":
            outcome = {"status": "proven_conflict", "reason": "current_combination_infeasible"}
        elif entry["priority"] == "must":
            # An alternative engine's missing must is a review error, never a soft choice.
            outcome = {"status": "review_rejected", "reason": "engine_omitted_must"}
        else:
            outcome = {"status": "not_selected_soft", "reason": "not_selected_in_this_solution"}
        outcomes.append({"item_id": item, "priority": entry["priority"], "group": entry["interest_group"], **outcome})
    return outcomes


def candidate_day(snapshot, result):
    activities = {a["activity_id"]: a for a in snapshot["activities"]}
    rests = {rest["rest_id"]: rest for rest in snapshot["planner_input"]["rests"]}
    rows = []
    for scheduled in sorted(result.schedule, key=lambda row: (row.start, -row.end, row.activity_id)):
        activity = activities.get(scheduled.activity_id)
        if activity is None:
            rows.append({**scheduled.model_dump(), "kind": "rest" if scheduled.activity_id in rests else "unknown",
                         "title": "休息" if scheduled.activity_id in rests else scheduled.activity_id,
                         "item_id": None, "place": None, "origin": "system", "satisfies_items": [],
                         "satisfies_meals": [], "selected_vendor": None, "parent_activity_id": None,
                         "cost": {"amount_minor": None, "unit": "unknown", "known": False}, "evidence": []})
            continue
        detail = snapshot["activity_details"][scheduled.activity_id]
        rows.append({**activity, **scheduled.model_dump(), "title": detail["title"],
                     "place": snapshot["locations"].get(activity["loc_id"]),
                     "selected_vendor": detail.get("selected_vendor"), "entry_only": activity["entry_only"]})
    # Only actual route legs belong in the candidate; alternatives remain in the input snapshot.
    problem = snapshot["planner_input"]
    transfers = {(row["from_loc"], row["to_loc"]): row for row in snapshot["transfers"]}
    legs, location, previous = [], problem["day"]["start"]["loc_id"], None
    for row in [row for row in rows if row.get("parent_activity_id") is None and row["kind"] not in ("rest", "unknown")]:
        destination = row["loc_id"]
        if location != destination:
            estimate = transfers.get((location, destination))
            legs.append({"from_activity_id": previous, "to_activity_id": row["activity_id"], "estimate": estimate})
        location, previous = destination, row["activity_id"]
    destination = problem["day"]["end"]["loc_id"]
    if location != destination:
        legs.append({"from_activity_id": previous, "to_activity_id": None, "estimate": transfers.get((location, destination))})
    return {"date": snapshot["date"], "activities": rows, "transfers": legs,
            "start": problem["day"]["start"], "end": problem["day"]["end"]}


def save_candidate(session, ctx, snapshot, result, candidate_id, checked):
    outcomes = interest_outcomes(snapshot, result)
    selected = {row["item_id"] for row in outcomes if row["status"] == "scheduled"}
    coverage = {group: {"participating": group in snapshot["participating_groups"],
                        "covered_items": [entry["item_id"] for entry in snapshot["entries"]
                                          if entry["interest_group"] == group and entry["item_id"] in selected
                                          and entry["priority"] != "backup"]} for group in ("play", "eat")}
    day = candidate_day(snapshot, result)
    meals = meal_coverage(snapshot, result.schedule)
    location = day["start"]
    for row in day["activities"]:
        row["satisfies_meals"] = [meal["need_id"] for meal in meals if row["activity_id"] in meal["activity_ids"]]
        if row["kind"] == "rest":
            row["place"] = location
        elif row.get("parent_activity_id") is None:
            location = row["place"]
    costs = {"known_minor": sum(row["cost"]["amount_minor"] or 0 for row in day["activities"] if row["cost"]["known"]),
             "unknown_items": [row["activity_id"] for row in day["activities"] if row["kind"] != "rest" and not row["cost"]["known"]]
                              + [f"transfer:{index}" for index in range(len(day["transfers"]))]}
    session.execute(update(CandidatePlan).where(CandidatePlan.trip_id == ctx.job.trip_id,
                                               CandidatePlan.status.in_(["draft", "confirmable"])).values(status="superseded"))
    session.add(CandidatePlan(
        candidate_id=candidate_id, trip_id=ctx.job.trip_id, job_id=ctx.job.job_id,
        input_snapshot_id=ctx.input_snapshot.input_snapshot_id, status="confirmable" if checked["confirmable"] else "draft",
        day=day, interest_outcomes=outcomes, coverage=coverage, meals=meals,
        costs=costs, assumptions=snapshot["assumptions"], review=checked,
        engine_version=result.engine_version, policy_version=result.policy_version, contract_version=result.contract_version,
        stop_reason=result.stop_reason, solve_seconds=result.solve_seconds,
    ))
    if not checked["confirmable"]:
        session.add(JobEvent(job_id=ctx.job.job_id, from_status="reviewing", to_status="reviewing",
                             detail={"reason": "review_rejected", "issues": checked["issues"]}))
    session.flush()


def save_conflict(session, ctx, snapshot, result, report_id):
    conflict = result.conflict
    session.add(ConflictReport(
        report_id=report_id, trip_id=ctx.job.trip_id, job_id=ctx.job.job_id, input_snapshot_id=ctx.input_snapshot.input_snapshot_id,
        involved={"activity_ids": conflict.involved_activity_ids, "items": conflict.involved_items,
                  "interest_outcomes": interest_outcomes(snapshot, result)}, constraints=conflict.constraints,
        explanation_facts={**conflict.explanation_facts, "conditions": snapshot["document"],
                           "fact_references": [{"object_type": kind, "object_id": identity, "revision": row.get("revision")}
                                               for kind, rows in snapshot["facts"].items() for identity, row in rows.items()],
                           "contract_version": result.contract_version, "stop_reason": result.stop_reason,
                           "solve_seconds": result.solve_seconds},
        scope="本次条件与候选范围", missing=snapshot["gaps"], completeness="proven_for_current_model",
        engine_version=result.engine_version, policy_version=result.policy_version,
    ))
    session.flush()


def plan(ctx, provider, engine) -> HandlerOutcome:
    dates = value(ctx.input_snapshot.requirement_document, "dates")
    if dates["start_date"] != dates["end_date"]:
        raise UnsupportedCapability("multi_day")
    ctx.advance("preparing")
    snapshot = prepare_snapshot(ctx, provider)
    ctx.advance("solving")
    references = {"gaps": snapshot["gaps"], "needs": snapshot["needs"]}
    if snapshot["business_result"]:
        ctx.advance("reviewing")
        return HandlerOutcome(business_result=snapshot["business_result"], result_ref=references)
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    result = call_engine(ctx, engine, problem)
    frozen = snapshot["planner_input"]
    if result.input_snapshot_id != frozen["input_snapshot_id"] or result.policy_version != frozen["policy_version"]:
        raise ValueError("Planner result does not match frozen input")
    if result.status == "unsupported":
        raise UnsupportedCapability(result.stop_reason)
    if result.status == "invalid_input":
        raise InvalidPlannerInput()
    ctx.advance("reviewing")
    references.update({"engine_version": result.engine_version, "policy_version": result.policy_version,
                       "contract_version": result.contract_version, "stop_reason": result.stop_reason,
                       "solve_seconds": result.solve_seconds})
    if result.status == "not_found_yet":
        references["interest_outcomes"] = [
            {"item_id": entry["item_id"], **snapshot["outcomes"].get(entry["item_id"],
             {"status": "not_found_yet", "reason": "calculation_incomplete"})} for entry in snapshot["entries"]
        ]
    if result.status == "feasible":
        candidate_id = uuid4()
        checked = review(snapshot, result.schedule)
        references["candidate_id"] = str(candidate_id)
        ctx.save_on_success(lambda session: save_candidate(session, ctx, snapshot, result, candidate_id, checked))
    elif result.status == "proven_conflict":
        report_id = uuid4()
        references["conflict_report_id"] = str(report_id)
        ctx.save_on_success(lambda session: save_conflict(session, ctx, snapshot, result, report_id))
    return HandlerOutcome(business_result=result.status, result_ref=references)
