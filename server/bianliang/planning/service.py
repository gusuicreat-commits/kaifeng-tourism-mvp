from concurrent.futures import ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from functools import partial
from time import monotonic
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from bianliang.content.opening import REGULAR_KIND, REGULAR_NOTE
from bianliang.jobs.errors import InvalidPlannerInput, JobInterrupted, UnsupportedCapability
from bianliang.jobs.handlers import HandlerOutcome
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot
from bianliang.planner.contract import PlannerInput, PlannerResult
from bianliang.planner.policy import POLICY, committed, dish_sellers, eaten_elsewhere, other_meals_at
from bianliang.planning.capabilities import require_capabilities
from bianliang.planning.facts import load_facts
from bianliang.planning.free_time import annotate_days
from bianliang.planning.meals import MEAL_LABELS
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.planning.opening_checks import check_openings, opening_conflict
from bianliang.planning.presentation import candidate_days, duration_suggestions
from bianliang.planning.costs import candidate_costs
from bianliang.planning.prepare import prepare, value
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.route_progress import RouteProgressReporter
from bianliang.planning.show_durations import resolve_show_estimates
from bianliang.planning.transfers import transfer_blocks_insertion
from bianliang.planning.visit_durations import resolve_model_estimates
from bianliang.planning.weather_rules import candidate_assumptions
from bianliang.workspace.fact_gaps import record_gap
from bianliang.workspace.models import InterestSnapshot


INTEREST_OMISSION_TEXT = {"transfer_unavailable": "到这里的路线暂时查不到，这次没有安排"}


def opening_assumptions(days):
    rule_counts = [sum(ref.get("object_type") == REGULAR_KIND for ref in activity.get("evidence", []))
                   for day in days for activity in day["activities"]]
    if not any(rule_counts):
        return []
    note = REGULAR_NOTE + ("多条规则重叠，按保守时段处理。" if max(rule_counts) > 1 else "")
    return [{"code": "regular_opening_hours", "detail": note}]


def freeze_preparation(session: Session, ctx, prepared: dict) -> dict:
    snapshot = session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id)
    if snapshot.fact_snapshot:
        return deepcopy(snapshot.fact_snapshot)
    prepared = deepcopy(prepared)
    if ctx.job.kind != "trial":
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


def prepare_snapshot(ctx, provider, weather=None, *, hotels=None, engine=None, model_client=None, prune_vendors=True,
                     previous=None) -> dict:
    # previous：同一任务里筛店后的结果不能确认、不筛店重新准备时，沿用第一次准备的资料和费用；
    # 系统推荐的住宿按全部门店重新挑（筛店时挑的可能是按排不出的空行程选的）。
    from bianliang.planning.multiday import commitment_entries, trip_dates

    with ctx.sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id)
        interests = session.get(InterestSnapshot, snapshot.interest_snapshot_id)
        entries, groups = deepcopy(interests.entries), list(interests.participating_groups)
        facts = previous["available_facts"] if previous else load_facts(session)
        from bianliang.expenses.service import frozen_expenses
        from bianliang.workspace.models import Trip

        expenses = previous["expense_context"] if previous else frozen_expenses(
            session, session.get(Trip, snapshot.trip_id), snapshot.expense_revision)
    document = ctx.input_snapshot.requirement_document
    day = date.fromisoformat(value(document, "dates")["start_date"])
    lodging = ctx.input_snapshot.lodging_snapshot or {}
    replan = ctx.input_snapshot.context.get("replan")
    opening_issues = check_openings(entries, document, facts, lodging, replan)
    model_estimates, show_estimates = {}, {}
    report_routes = partial(ctx.timing.route_progress, report=RouteProgressReporter(ctx.heartbeat))
    # 为挑住宿先按没住宿的行程查路，等待页把它算在"挑选住宿"这一步里。
    lodging_routes = partial(ctx.timing.route_progress, report=RouteProgressReporter(
        lambda *, progress: ctx.heartbeat(progress={**progress, "for_lodging": True})))

    def build(lodging, *, provisional=False, failures=None):
        return prepare(str(ctx.input_snapshot.input_snapshot_id), entries, document, groups, day, facts, provider,
                       lodging=lodging, expense_context=expenses, weather=None if provisional else weather,
                       replan=replan, lodging_failures=failures, provisional=provisional, opening_issues=opening_issues,
                       model_estimates=model_estimates, show_estimates=show_estimates, prune_vendors=prune_vendors,
                       coverage_exceptions=ctx.input_snapshot.context.get("coverage_exceptions", []),
                       interest_snapshot_id=str(ctx.input_snapshot.interest_snapshot_id),
                       report_routes=lodging_routes if provisional else report_routes)

    if opening_issues:
        return build(lodging)
    estimated_entries = commitment_entries(entries, lodging.get("commitments", []), facts)
    model_estimates = resolve_model_estimates(ctx.sessions, estimated_entries, document, facts, model_client)
    dates = trip_dates(document)
    show_estimates = resolve_show_estimates(ctx.sessions, estimated_entries, dates, facts, model_client)
    failures = None
    if hotels is not None and ctx.job.kind in ("initial", "alternative", "resume_after_facts", "replan"):
        from bianliang.planning.lodging import missing_nights, recommend, search_missing

        def before_query():
            if ctx.should_stop():
                raise JobInterrupted()
            ctx.heartbeat(progress={"stage": "solve"})

        # 带着重排范围的任务（含补齐资料后继续、换个方案）都只给范围内的晚上查。
        if replan:
            dates = [current for current in dates if str(current) in replan["scope"]["dates"]]
        missing = [str(night) for night in missing_nights(dates, {row["night_date"] for row in lodging.get("overnights", [])})]
        options, failures = search_missing(dates, document, lodging, hotels, before_query)
        if options:
            if replan:
                # 只扩充准备阶段的住宿变更清单。试排先剔除同晚旧估价，正式排程再一起替换两侧端点和费用。
                scope = replan["scope"]
                changed = sorted(set(scope.get("overnight_nights", [])) | options.keys())
                replan = {**replan, "scope": {**scope, "overnight_nights": changed}}
            draft = build(lodging, provisional=True)
            ctx.heartbeat(progress={"stage": "solve"})
            provisional_result = call_engine(ctx, engine, PlannerInput.model_validate(draft["planner_input"])) if draft["planner_input"] else None
            if provisional_result is not None and provisional_result.schedule is not None:
                days = candidate_days(draft, provisional_result.schedule)
            else:
                days = [{"date": str(current), "activities": [], "start": (part or {}).get("start"),
                         "end": (part or {}).get("end"), "transfers": []}
                        for current, part in zip(dates, draft["days"])]
            selected, selection_failures = recommend(options, days, document, expenses,
                                                     candidate_costs(draft, without_stay_legs(days, missing)),
                                                     exact=provisional_result is not None and provisional_result.schedule is not None)
            lodging = {**lodging, "overnights": [*lodging.get("overnights", []), *selected]}
            failures.update(selection_failures)
    return build(lodging, failures=failures)


def without_stay_legs(days, nights):
    # 试排时缺住宿的晚上两侧暂用旅行起终点，这两段会被住宿替换，不算进挑住宿时的预算。
    following = {str(date.fromisoformat(night) + timedelta(days=1)) for night in nights}
    return [{**day, "transfers": [leg for leg in day["transfers"]
                                  if not (day["date"] in nights and leg.get("to_activity_id") is None
                                          or day["date"] in following and leg.get("from_activity_id") is None)]}
            for day in days]


def with_heartbeat(ctx, function, *args):
    # Keep the independent engine's callable contract free of worker/database callbacks.
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(function, *args)
        while True:
            try:
                return future.result(timeout=ctx.heartbeat_interval)
            except TimeoutError:
                if future.done():
                    raise
                if ctx.should_stop():
                    raise JobInterrupted()
                ctx.heartbeat()


def call_engine(ctx, engine, problem):
    with ctx.timing.solving():
        return PlannerResult.model_validate(with_heartbeat(ctx, engine, problem))


def solve_frozen(ctx, engine, snapshot):
    frozen = snapshot["planner_input"]
    problem = PlannerInput.model_validate(frozen)
    # 等待页按开始时刻和上限显示"排行程"这一步走了多久。
    ctx.heartbeat(progress={"stage": "solve", "started_at": datetime.now(UTC).isoformat(),
                            "max_seconds": min(POLICY.max_seconds, problem.budget.max_seconds)})
    result = call_engine(ctx, engine, problem)
    # 和冻结的输入比，不和交给引擎的对象比（引擎可能改动它）。
    if result.input_snapshot_id != frozen["input_snapshot_id"] or result.policy_version != frozen["policy_version"]:
        raise ValueError("trial_result_input_mismatch" if ctx.job.kind == "trial" else "Planner result does not match frozen input")
    if result.status == "unsupported":
        raise UnsupportedCapability(result.stop_reason)
    if result.status == "invalid_input":
        raise InvalidPlannerInput(result.stop_reason)
    return result


def prepare_and_solve(ctx, engine, build):
    """准备、冻结、求解。篮子里的菜筛过店、结果又不是可确认的行程（缺资料、要游客补信息、排不出或复核不过）时，
    不筛店重新准备再排一次，结果和不筛店时一样；准备结果只冻结最后用的那一份。"""
    ctx.advance("preparing")
    with ctx.sessions() as session:
        frozen = deepcopy(session.get(PlanningInputSnapshot, ctx.input_snapshot.input_snapshot_id).fact_snapshot)
    prepared, result = frozen or build(), None
    if not frozen and any(row["code"] == "basket_dish_vendors_pruned" for row in prepared["assumptions"]):
        keep = False
        # 有餐次找不到能用的店（可能因忌口把必吃的一顿降成可选）时，筛掉的店里也许就有能用的，直接按全部门店重来。
        if not prepared["business_result"] and not any(gap["field"] == "meal_vendor" for gap in prepared["gaps"]):
            require_capabilities(engine, prepared, trial=ctx.job.kind == "trial")
            ctx.advance("solving")
            started = monotonic()
            result = solve_frozen(ctx, engine, prepared)
            # 还没找到方案时不重来：店更多只会更难找，和不筛店时结果一样。
            keep = result.status == "not_found_yet" or (
                result.status == "feasible" and review(prepared, result.schedule)["confirmable"])
        if not keep:
            first = prepared
            prepared, result = build(prune_vendors=False, previous=first), None
            prepared["assumptions"].append({"code": "basket_dish_vendors_retried",
                                            "detail": "只排最顺路的几家店时结果不能确认，已用全部可选门店重新规划。"})
    snapshot = prepared if frozen else ctx.checkpoint(lambda session: freeze_preparation(session, ctx, prepared))
    ctx.timing.prepared()
    if not snapshot.get("opening_issues"):
        require_capabilities(engine, snapshot, trial=ctx.job.kind == "trial")
    ctx.advance("solving")
    if snapshot["business_result"]:
        return snapshot, None, None, None
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    if result is None or snapshot["planner_input"] != prepared["planner_input"]:
        started = monotonic()
        result = solve_frozen(ctx, engine, snapshot)
    # 备选比较只用主求解剩下的时间。
    deadline = started + min(POLICY.max_seconds, problem.budget.max_seconds)
    return snapshot, result, problem, deadline


def interest_outcomes(snapshot, result, pace_notes=None):
    activities = {a["activity_id"]: a for a in snapshot["activities"]}
    selected = {item for row in result.schedule or [] if row.activity_id in activities
                for item in activities[row.activity_id]["satisfies_items"]}
    selected.update(snapshot.get("covered_items", []))
    problem = snapshot.get("planner_input")
    sellers = dish_sellers(PlannerInput.model_validate(problem)) if problem and result.schedule else {}
    outcomes = []
    for entry in snapshot["entries"]:
        item = entry["item_id"]
        previous = snapshot["outcomes"].get(item)
        if result.stop_reason == "required_visit_unavailable" and item in result.conflict.involved_items:
            outcome = {"status": "proven_conflict", "reason": result.stop_reason}
        elif item in selected:
            outcome = {"status": "scheduled", "reason": "selected"}
        elif entry["priority"] == "backup":
            outcome = {"status": "backup_not_used", "reason": "backup_not_used"}
        elif entry["priority"] == "want" and (used := alternative_used(snapshot, result.schedule, item, sellers=sellers)):
            from bianliang.planning.replan import alternative_outcome

            outcome = alternative_outcome(snapshot["entries"], item, used)
        elif previous:
            outcome = previous
        elif result.stop_reason == "required_visit_unavailable":
            outcome = {"status": "not_evaluated", "reason": result.stop_reason}
        elif result.status == "proven_conflict":
            outcome = {"status": "proven_conflict", "reason": "current_combination_infeasible"}
        elif entry["priority"] == "must":
            # An alternative engine's missing must is a review error, never a soft choice.
            outcome = {"status": "review_rejected", "reason": "engine_omitted_must"}
        else:
            reason = result.interest_reasons.get(item, {"reason": "not_selected_in_this_solution"})
            if reason["reason"] == "no_feasible_time" and transfer_blocks_insertion(snapshot, result.schedule, item):
                reason = {"reason": "transfer_unavailable"}
            outcome = {"status": "not_selected_soft", **reason}
            text = omission_text(snapshot, entry, reason, (pace_notes or {}).get(item))
            if text:
                outcome["reason_text"] = text
        outcomes.append({"item_id": item, "priority": entry["priority"], "group": entry["interest_group"], **outcome})
    return outcomes


def alternative_used(snapshot, schedule, item, *, sellers=None):
    """想去的店卖的篮子里的菜，都已排在篮子里另一家卖它的店吃时，返回 [(吃这道菜的店, 菜)]（总纲第 6 节，用户 2026-12-12 同意）。"""
    problem = snapshot.get("planner_input")
    if (not problem or schedule is None
            or committed(snapshot["activities"], problem.get("required_options", []), item, problem.get("paid_items", []))):
        return None
    if sellers is None:
        sellers = dish_sellers(PlannerInput.model_validate(problem))
    chosen = {row.activity_id for row in schedule}
    if any(row["activity_id"] in chosen for row in other_meals_at(snapshot["activities"], item)):
        return None
    used = []
    for dish in sorted(dish for dish, stores in sellers.items() if item in stores):
        stores = sorted(row["item_id"] for row in eaten_elsewhere(snapshot["activities"], sellers[dish], dish, item)
                        if row["activity_id"] in chosen)
        if not stores:
            return None
        used.append((stores[0], dish))
    return used


def omission_text(snapshot, entry, detail, pace_note=None):
    reason = detail["reason"]
    if reason in INTEREST_OMISSION_TEXT:
        return INTEREST_OMISSION_TEXT[reason]
    titles = {row["item_id"]: row.get("title") or row["item_id"] for row in snapshot["entries"]}
    title = titles[entry["item_id"]]
    related = [titles.get(item, item) for item in detail.get("related_items", []) if item != entry["item_id"]]
    if reason == "pace_cost_exceeded":
        return '这次按你的节奏没排。' + (pace_note or '')
    if reason == "displaced_by_stated_preference":
        return (f"为了满足{'、'.join(related)}的日期或时段偏好，{title}未排入。" if related else
                f"为了优先满足你选定的日期或时段，{title}未排入。")
    if reason == "displaced_by_higher_rank" and related:
        return f"与排名更靠前的{related[0]}无法同时安排，{title}未排入。"
    if reason == "displaced_by_meal":
        needs = {meal["need_id"]: meal["meal"] for meal in snapshot["planner_input"]["meal_needs"]}
        meals = "、".join(dict.fromkeys(MEAL_LABELS[needs[identity]] for identity in detail["related_meals"]))
        return f"为安排{meals}放不下{title}。"
    if reason == "relaxed_stop_cap":
        return f"轻松节奏每天最多 4 站，{title}未排入。"
    if reason == "no_feasible_time":
        return f"按当前时间和条件，排不进{title}。"
    return None


def build_candidate(session, ctx, snapshot, result, candidate_id, checked, pace_notes=None):
    outcomes = interest_outcomes(snapshot, result, pace_notes)
    selected = {row["item_id"] for row in outcomes if row["status"] == "scheduled"}
    coverage = {group: {"participating": group in snapshot["planner_input"]["participating_groups"],
                        "covered_items": [entry["item_id"] for entry in snapshot["entries"]
                                          if entry["interest_group"] == group and entry["item_id"] in selected
                                          and entry["priority"] != "backup"]} for group in ("play", "eat")}
    from bianliang.workspace.coverage import exception_offer

    interests = session.get(InterestSnapshot, ctx.input_snapshot.interest_snapshot_id)
    for group, row in coverage.items():
        row["exception_accepted"] = any(entry["group"] == group for entry in snapshot.get("coverage_exceptions", []))
        if row["participating"] and not row["covered_items"] and not row["exception_accepted"]:
            row["coverage_exception_offer"] = exception_offer(session, interests, group)
    days = candidate_days(snapshot, result.schedule)
    meals = meal_coverage(snapshot, result.schedule, result.meal_reasons)
    costs = candidate_costs(snapshot, days)
    item_costs = {item["activity_id"]: item for item in costs["items"] if "activity_id" in item}
    for day in days:
        location = day["start"]
        for row in day["activities"]:
            if row["kind"] == "rest":
                row["place"] = location
            else:
                row["cost"] = item_costs.get(row["activity_id"], row["cost"])
                if row.get("parent_activity_id") is None:
                    location = row["place"]
    from bianliang.planning.replan import canonical_days, check_preserved, diff, merge_days, preserved_meals

    canonical_days(snapshot, days, costs)
    annotate_days(session, days, snapshot, ctx.input_snapshot)
    for meal in meals:
        meal["activity_ids"] = [snapshot.get("stable_ids", {}).get(identity, identity) for identity in meal["activity_ids"]]
    days = merge_days(snapshot, days)
    issues = check_preserved(snapshot, days)
    if issues:
        # 冲突试算已按同一依据加过住宿衔接问题，不重复列。
        checked = {**checked, "confirmable": False,
                   "issues": [*checked["issues"], *(row for row in issues if row not in checked["issues"])]}
    comparison = snapshot.get("replan")
    if comparison is None and ctx.input_snapshot.base_itinerary_version_id:
        from bianliang.itinerary.models import ItineraryVersion
        from bianliang.planning.replan import base_days

        base_version = session.get(ItineraryVersion, ctx.input_snapshot.base_itinerary_version_id)
        comparison = {"base": base_version.content}
        dates = {day["date"] for day in base_days(comparison) + days}
        comparison["scope"] = {"dates": sorted(dates), "full_trip": True}
    difference = diff(comparison, days, costs, snapshot.get("overnights", [])) if comparison else {}
    from bianliang.planning.timing_notices import session_tradeoffs, timing_tradeoffs

    timing_notices = timing_tradeoffs(snapshot, days) + session_tradeoffs(snapshot, days)
    for row in outcomes:
        reasons = [notice["text"] for notice in timing_notices if notice["item_id"] == row["item_id"]]
        if reasons:
            row["unmet_preferences"] = reasons
    weather = snapshot.get("weather", [])
    if snapshot.get("replan"):
        base = snapshot["replan"]["base"]
        dates = snapshot["replan"]["scope"]["dates"]
        meals = sorted([*preserved_meals(snapshot["replan"], meals), *meals], key=lambda row: row["date"])
        weather = [*deepcopy([row for row in base.get("weather", []) if row["date"] not in dates]), *weather]
    if difference:
        titles = {entry["item_id"]: entry.get("title", entry["item_id"]) for entry in snapshot["entries"]}
        difference["soft_tradeoffs"] = [*timing_notices, *[
            {"item_id": row["item_id"], "reason": row["reason"], "text": row.get("reason_text") or f"{titles[row['item_id']]}未排入本次方案，保留在素材篮。"}
            for row in outcomes if row["status"] == "not_selected_soft"]]
    return CandidatePlan(
        candidate_id=candidate_id, trip_id=ctx.job.trip_id, job_id=ctx.job.job_id,
        input_snapshot_id=ctx.input_snapshot.input_snapshot_id, status="confirmable" if checked["confirmable"] and ctx.job.kind != "trial" else "draft",
        day=days[0], days=days, weather=weather, interest_outcomes=outcomes, coverage=coverage, meals=meals,
        costs=costs, assumptions=[*candidate_assumptions(snapshot, days), *opening_assumptions(days)],
        review=checked, diff=difference,
        engine_version=result.engine_version, policy_version=result.policy_version, contract_version=result.contract_version,
        stop_reason=result.stop_reason, solve_seconds=result.solve_seconds,
    )


def save_candidate(session, ctx, snapshot, result, candidate_id, checked, alternatives=None, pace_notes=None):
    pace_notes = pace_notes or {}
    primary = build_candidate(session, ctx, snapshot, result, candidate_id, checked, pace_notes.get('default'))
    if ctx.job.kind != "trial":
        from bianliang.jobs.models import PlanningJob

        trial_jobs = select(PlanningJob.job_id).where(PlanningJob.kind == "trial")
        session.execute(update(CandidatePlan).where(CandidatePlan.trip_id == ctx.job.trip_id,
                                                   CandidatePlan.job_id.not_in(trial_jobs),
                                                   CandidatePlan.status.in_(["draft", "confirmable"])).values(status="superseded"))
    if alternatives and primary.status == "confirmable":
        from bianliang.planning.transfers import with_transfer_overrides

        primary.tradeoff_options = []
        for kind, (alternate_result, overrides, alternate_review, summaries) in alternatives.items():
            alternate = build_candidate(session, ctx, with_transfer_overrides(snapshot, overrides),
                                        alternate_result, uuid4(), alternate_review, pace_notes.get(kind))
            if alternate.status != "confirmable":
                continue
            alternate.variant = kind
            alternate.transfer_overrides = overrides
            primary.tradeoff_options.append({"candidate_id": str(alternate.candidate_id), "kind": kind,
                "summary": summaries[0], "action_label": "换成这个" if kind == "meal" else "换成省钱方案"})
            alternate.tradeoff_options = [{"candidate_id": str(primary.candidate_id), "kind": "default",
                "summary": summaries[1], "action_label": "换回原安排" if kind == "meal" else "换回省时方案"}]
            session.add(alternate)
    session.add(primary)
    if not primary.review["confirmable"]:
        session.add(JobEvent(job_id=ctx.job.job_id, from_status="reviewing", to_status="reviewing",
                             detail={"reason": "review_rejected", "issues": primary.review["issues"]}))
    session.flush()


def save_conflict(session, ctx, snapshot, result, report_id):
    conflict = result.conflict
    required_meals = [{"date": need["date"], "meal": need["meal"], "need_id": need["need_id"],
                       "text": f"{need['date']}的{MEAL_LABELS[need['meal']]}已设为一定要吃，当前条件无法全部满足。"}
                      for need in snapshot.get("meal_needs", [])
                      if need.get("required") and f"meal:{need['need_id']}" in conflict.constraints]
    session.add(ConflictReport(
        report_id=report_id, trip_id=ctx.job.trip_id, job_id=ctx.job.job_id, input_snapshot_id=ctx.input_snapshot.input_snapshot_id,
        involved={"activity_ids": conflict.involved_activity_ids, "items": conflict.involved_items,
                  "interest_outcomes": interest_outcomes(snapshot, result)}, constraints=conflict.constraints,
        explanation_facts={**conflict.explanation_facts, "conditions": snapshot["document"],
                           **({"required_meals": required_meals} if required_meals else {}),
                           "fact_references": [{"object_type": kind, "object_id": identity, "revision": row.get("revision")}
                                               for kind, rows in snapshot["facts"].items() for identity, row in rows.items()],
                           "contract_version": result.contract_version, "stop_reason": result.stop_reason,
                           "solve_seconds": result.solve_seconds},
        scope="本次条件与候选范围", missing=snapshot["gaps"], completeness="proven_for_current_model",
        engine_version=result.engine_version, policy_version=result.policy_version,
    ))
    session.flush()
    if ctx.job.kind != "trial" and result.stop_reason != "required_visit_unavailable":
        from bianliang.workflow.adjustments import generate_adjustments

        generate_adjustments(session, ctx, snapshot, session.get(ConflictReport, report_id))


def plan(ctx, provider, engine, weather=None, *, hotels=None, model_client=None) -> HandlerOutcome:
    build = partial(prepare_snapshot, ctx, provider, weather, hotels=hotels, engine=engine, model_client=model_client)
    snapshot, result, problem, deadline = prepare_and_solve(ctx, engine, build)
    references = {"gaps": snapshot["gaps"], "needs": snapshot["needs"],
                  "visit_duration_estimates": duration_suggestions(snapshot)}
    if snapshot["business_result"] == "proven_conflict":
        result = opening_conflict(snapshot)
        references["opening_issues"] = result.conflict.explanation_facts["opening_issues"]
    elif snapshot["business_result"]:
        if snapshot.get("opening_issues"):
            references["opening_issues"] = snapshot["opening_issues"]
        ctx.advance("reviewing")
        return HandlerOutcome(business_result=snapshot["business_result"], result_ref=references)
    ctx.advance("reviewing")
    references.update({"engine_version": result.engine_version, "policy_version": result.policy_version,
                       "contract_version": result.contract_version, "stop_reason": result.stop_reason,
                       "solve_seconds": result.solve_seconds, "stage_report": [row.model_dump() for row in result.stage_report]})
    if result.status == "not_found_yet":
        references["interest_outcomes"] = [
            {"item_id": entry["item_id"], **snapshot["outcomes"].get(entry["item_id"],
             {"status": "not_found_yet", "reason": "calculation_incomplete"})} for entry in snapshot["entries"]
        ]
    if result.status == "feasible":
        references["visit_duration_estimates"] = duration_suggestions(snapshot, result.schedule)
        candidate_id = uuid4()
        checked = review(snapshot, result.schedule)
        outcomes = interest_outcomes(snapshot, result)
        references["coverage"] = {group: {"participating": group in snapshot["participating_groups"],
            "covered_items": [row["item_id"] for row in outcomes if row["group"] == group and row["status"] == "scheduled"
                              and row["priority"] != "backup"]} for group in ("play", "eat")}
        from bianliang.workspace.coverage import exception_offer

        with ctx.sessions() as session:
            interests = session.get(InterestSnapshot, ctx.input_snapshot.interest_snapshot_id)
            offers = [exception_offer(session, interests, group) for group, row in references["coverage"].items()
                      if row["participating"] and not row["covered_items"]
                      and not any(entry["group"] == group for entry in snapshot.get("coverage_exceptions", []))]
        references["coverage_exception_offers"] = offers
        if len(offers) == 1:
            references["coverage_exception_offer"] = offers[0]
        references["candidate_id"] = str(candidate_id)
        from bianliang.planner.solver import solve
        from bianliang.planning.tradeoffs import candidate_comparisons

        alternatives, pace_notes = {}, {}
        if engine is solve and ctx.job.kind != "trial" and checked["confirmable"]:
            with ctx.timing.solving():
                alternatives, pace_notes = with_heartbeat(ctx, candidate_comparisons, snapshot, problem, result, deadline)
            for kind, (alternate, *_) in alternatives.items():
                references[f"{kind}_stage_report"] = [row.model_dump() for row in alternate.stage_report]
        ctx.save_on_success(lambda session: save_candidate(session, ctx, snapshot, result, candidate_id, checked,
                                                           alternatives, pace_notes))
    elif result.status == "proven_conflict":
        report_id = uuid4()
        references["conflict_report_id"] = str(report_id)
        groups = [group for group in snapshot["participating_groups"] if f"coverage:{group}" in result.conflict.constraints]
        if groups and ctx.job.kind != "trial":
            from bianliang.workspace.coverage import exception_offer

            with ctx.sessions() as session:
                interests = session.get(InterestSnapshot, ctx.input_snapshot.interest_snapshot_id)
                offers = [exception_offer(session, interests, group) for group in groups]
            references["coverage"] = {group: {"participating": True, "covered_items": []} for group in groups}
            references["coverage_exception_offers"] = offers
            if len(offers) == 1:
                references["coverage_exception_offer"] = offers[0]
        ctx.save_on_success(lambda session: save_conflict(session, ctx, snapshot, result, report_id))
    return HandlerOutcome(business_result=result.status, result_ref=references)
