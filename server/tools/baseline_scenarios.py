import os
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from math import ceil
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bianliang.itinerary import confirmation, lifecycle, progress
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.schemas import ConfirmItinerary, LifecycleWrite, ProgressWrite
from bianliang.jobs import service as jobs
from bianliang.jobs.errors import JobError
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.schemas import CreateJob
from bianliang.jobs.worker import Worker
from bianliang.planner.contract import Budget
from bianliang.planner.solver import solve
from bianliang.planning.handler import make_handler
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.planning.transfers import Estimate, Gap
from bianliang.providers.amap import point_text
from bianliang.providers.coordinates import distance_m, gcj02_point
from bianliang.providers.models import ProviderSnapshot
from bianliang.requirements import service as requirements
from bianliang.requirements.errors import RequirementError
from bianliang.workspace import service as workspace
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.schemas import BasketItemWrite


DATABASE_URL = os.environ.get("BL_BASELINE_DATABASE_URL", "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_baseline")
CLOCK = datetime(2026, 11, 21, 8, tzinfo=ZoneInfo("Asia/Shanghai"))
PROVENANCE = {"channel": "text"}
OWNER = "rf0-baseline"
NORTH_STATION = {"label": "开封北站", "lat": 34.839203, "lon": 114.261641, "coordinate_system": "gcj02",
                 "source": "amap_poi", "poi_id": "B017A0N31O"}
OVERNIGHT = {"label": "鼓楼附近住处", "lat": 34.7925, "lon": 114.3536, "coordinate_system": "gcj02",
             "source": "map_pick"}
GARDEN = ("place:pl_wb_000001", "must")
SHOW = ("program:prg_wb_000009", "must")
WALL = ("place:pl_wb_000010", "must")


@dataclass(frozen=True)
class Scenario:
    first: str
    basket: tuple[tuple, ...]
    last: str | None = None
    start: str = "09:00"
    end: str = "21:00"
    party_breakdown: bool = True
    replan: str | None = None

    def day_windows(self):
        return {"default": {"start": self.start, "end": self.end}, "overrides": {}}


SCENARIOS = {
    "S1": Scenario("2026-11-22", (GARDEN,), start="08:00"),
    "S2": Scenario("2026-11-21", (GARDEN, ("place:pl_wb_000002", "want", 1),
                                  ("place:pl_wb_000008", "want", 2)), last="2026-11-22"),
    "S3": Scenario("2026-11-22", (GARDEN, (WALL[0], "want")), party_breakdown=False),
    "S4": Scenario("2026-11-28", (GARDEN, SHOW, ("place:pl_wb_000013", "want")), end="22:00"),
    "S5": Scenario("2026-11-28", (GARDEN, SHOW), end="22:00"),
    "S6": Scenario("2026-11-23", (WALL,)),
    "S7": Scenario("2026-11-23", (("place:pl_wb_000002", "must"), WALL, ("place:pl_wb_000006", "must"))),
    "S8": Scenario("2026-11-28", (SHOW, GARDEN), last="2026-11-29", end="22:00"),
    "S9": Scenario("2026-11-22", (("food:food_wb_000001", "want"), (GARDEN[0], "want"))),
}
SCENARIOS["S10"] = replace(SCENARIOS["S4"], replan="remaining_day")
SCENARIOS["S11"] = replace(SCENARIOS["S8"], replan="second_day")


class DistanceTransfers:
    def __init__(self, session):
        rows = session.execute(select(ProviderSnapshot.params, ProviderSnapshot.data).where(
            ProviderSnapshot.provider == "amap", ProviderSnapshot.capability == "route", ProviderSnapshot.status == "ok",
            ProviderSnapshot.params["mode"].astext == "taxi",
        ).order_by(ProviderSnapshot.fetched_at, ProviderSnapshot.snapshot_id))
        self.fares = {}
        for params, data in rows:
            fare = data.get("modes", {}).get("taxi", {}).get("cost")
            if fare and fare["known"]:
                self.fares[params["date"], params["origin"], params["destination"]] = fare

    def estimate(self, origin, destination, modes, day):
        first = gcj02_point(origin.lon, origin.lat, origin.coordinate_system)
        second = gcj02_point(destination.lon, destination.lat, destination.coordinate_system)
        if first is None or second is None:
            return Gap("coordinate_unavailable")
        meters = distance_m(first, second)
        fare = self.fares.get((str(day), point_text(first), point_text(second)))
        return Estimate(ceil(meters * 3 / 1000) + 5, modes[0],
                        {"kind": "baseline", "distance_m": round(meters), "cost": fare})


def change(field, value=None, *, state="value"):
    return {"field": field, "state": state, "value": value, "provenance": PROVENANCE}


def apply_conditions(session, trip, changes):
    result = requirements.apply_changes(session, trip, trip.requirement_revision, changes, now=CLOCK)
    if result.rejected:
        raise RequirementError(422, "baseline_conditions_rejected", rejected=result.rejected)
    return result


def create_initial_job(session, scenario):
    trip = workspace.create_trip(session, OWNER, "kaifeng")
    party = {"size": 2, **({"breakdown": {"adult": 2}} if scenario.party_breakdown else {})}
    apply_conditions(session, trip, [
        change("dates", {"start_date": scenario.first, "end_date": scenario.last or scenario.first}),
        change("day_windows", scenario.day_windows()), change("start_point", NORTH_STATION),
        change("end_point", NORTH_STATION), change("party", party), change("transport_modes", ["taxi"]),
        change("budget", state="unlimited"),
    ])
    if scenario.last:
        put_overnight(session, trip.trip_id, OWNER, date.fromisoformat(scenario.first), OvernightWrite(
            expected_lodging_revision=trip.lodging_revision, kind="custom_location", place=OVERNIGHT, provenance=PROVENANCE,
        ))
    for item, priority, *rank in scenario.basket:
        workspace.put_item(session, trip.trip_id, OWNER, item, BasketItemWrite(
            expected_revision=trip.basket_revision, priority=priority, rank=rank[0] if rank else None,
        ))
    workspace.confirm_interests(session, trip.trip_id, OWNER, trip.basket_revision)
    job, _ = jobs.create_job(session, trip.trip_id, OWNER, CreateJob(kind="initial", idempotency_key="initial"))
    return job


def confirm_candidate(session, candidate):
    trip = workspace.get_trip(session, candidate.trip_id, OWNER)
    confirmation.confirm(session, trip.trip_id, OWNER, ConfirmItinerary(
        candidate_id=candidate.candidate_id, idempotency_key="confirm", expected_base_itinerary_version_id=None,
        expected_progress_version=trip.progress_version,
    ), now=CLOCK)


def create_replan_job(session, candidate, scenario):
    trip = workspace.get_trip(session, candidate.trip_id, OWNER, lock=True)
    if scenario.replan == "second_day":
        windows = scenario.day_windows()
        windows["overrides"][scenario.last] = {"start": "10:00", "end": scenario.end}
        result = apply_conditions(session, trip, [change("day_windows", windows)])
        if not result.adjustment or "job_id" not in result.adjustment:
            raise JobError(422, "adjustment_job_missing", adjustment=result.adjustment)
        return jobs.get_job(session, UUID(result.adjustment["job_id"]), OWNER)

    first = next((row for row in candidate.day["activities"] if row["place"] and row["kind"] != "rest"
                  and row.get("parent_activity_id") is None), None)
    if first is None:
        raise JobError(422, "first_stop_missing")
    lifecycle.change_lifecycle(session, trip.trip_id, OWNER, LifecycleWrite(action="start", idempotency_key="start"))
    event_minute = min(first["start"], 13 * 60)
    arrived = datetime.combine(date.fromisoformat(scenario.first), time(*divmod(event_minute, 60)), CLOCK.tzinfo)
    progress.record(session, trip.trip_id, OWNER, ProgressWrite(
        activity_id=first["activity_id"], kind="arrived", occurred_at=arrived, expected_progress_version=trip.progress_version,
        idempotency_key="arrive", provenance=PROVENANCE,
    ))
    place = first["place"]
    anchor = fields(place, "place_id", "label", "lat", "lon", "coordinate_system")
    job, _ = jobs.create_job(session, trip.trip_id, OWNER, CreateJob(
        kind="replan", idempotency_key="replan", scope={"dates": [scenario.first], "anchor": {**anchor, "time": "13:00"}},
    ), today=CLOCK.date())
    return job


def fields(record, *keys):
    return {key: record[key] for key in keys if key in record}


def activity_record(row):
    return {**fields(row, "activity_id", "kind", "item_id", "start", "end", "parent_activity_id", "selected_vendor", "dining"),
            "dish": (row.get("meal_pick") or {}).get("dish"),
            "in_park_meal": row["kind"] == "meal" and row.get("parent_activity_id") is not None,
            "visit_duration": fields(row.get("visit_duration") or {}, "explanation")}


def day_record(day):
    return {"date": day["date"], "start_loc": day["start"]["loc_id"], "end_loc": day["end"]["loc_id"],
            "activities": [activity_record(row) for row in day["activities"]],
            "transfers": [{**fields(leg, "from_activity_id", "to_activity_id"),
                           **fields(leg.get("estimate") or {}, "from_loc", "to_loc", "minutes", "mode")}
                          for leg in day["transfers"]]}


def cost_record(costs):
    return {**fields(costs, "known_total_minor", "unknown_count"), "items": [fields(
        row, "activity_id", "transfer", "night", "date", "category", "amount_minor", "unit", "quantity", "known", "reason",
        "covered_by", "ticket_product_id", "ticket_first_date",
    ) for row in costs["items"]]}


def activity_mapping(preparation, days, schedule):
    before = preparation["replan"]["base"].get("days") or [preparation["replan"]["base"]["day"]]
    old_ids = {row["activity_id"] for day in before for row in day["activities"]}
    selected_ids = {row["activity_id"] for day in days for row in day["activities"]}
    stable_ids = preparation.get("stable_ids", {})
    reused = {identity: identity for identity in sorted(old_ids & selected_ids)}
    for row in schedule:
        internal = row.activity_id
        stable = stable_ids.get(internal, internal)
        if stable in reused:
            reused[internal] = stable
    return reused


def job_record(job, candidate, conflict, preparation, result):
    reference = job.result_ref or {}
    conflicts = {"solver": result.conflict.model_dump(mode="json") if result and result.conflict else None,
                 "review": candidate.review["issues"] if candidate else [], "job_error": job.error,
                 "blocking_gaps": [gap for gap in reference.get("gaps", []) if gap["requirement"] == "blocking"]}
    if candidate:
        outcomes = candidate.interest_outcomes
    elif conflict:
        outcomes = conflict.involved["interest_outcomes"]
    else:
        outcomes = reference.get("interest_outcomes") or [
            {"item_id": entry["item_id"], **preparation["outcomes"][entry["item_id"]]}
            for entry in preparation.get("entries", []) if entry["item_id"] in preparation.get("outcomes", {})
        ]
    record = {"status": job.business_result or job.status, "worker_status": job.status,
              "solve_status": result.stop_reason if result else None, "objective": result.objective if result else None,
              "score_layers": getattr(result, "score_layers", None),
              "confirmable": bool(candidate and candidate.status == "confirmable"), "conflicts": conflicts,
              "days": [], "meals": [], "costs": None,
              "not_scheduled": [row for row in outcomes if row["status"] != "scheduled"]}
    if candidate:
        days = candidate.days or [candidate.day]
        record.update(days=[day_record(day) for day in days], meals=candidate.meals, costs=cost_record(candidate.costs))
        if job.kind == "replan":
            record.update(replan={"reused_activity_ids": activity_mapping(preparation, days, result.schedule),
                                  "diff": candidate.diff})
    return record


def run_job(sessions, transfers, job):
    results = []

    def baseline_engine(problem):
        result = solve(problem.model_copy(update={"budget": Budget(workers=1, max_seconds=120)}))
        results.append(result)
        return result

    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=transfers, engine=baseline_engine))
    if not Worker(sessions, handlers=handlers).run_once(job_id=job.job_id):
        raise JobError(409, "baseline_job_not_claimed")
    with sessions() as session:
        job = jobs.get_job(session, job.job_id, OWNER)
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id, CandidatePlan.variant == "default"))
        conflict = session.get(ConflictReport, UUID(job.result_ref["conflict_report_id"])) if job.business_result == "proven_conflict" else None
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        record = job_record(job, candidate, conflict, snapshot.fact_snapshot or {}, results[-1] if results else None)
        for gap in record["conflicts"]["blocking_gaps"]:
            if gap.get("object_id") == str(snapshot.input_snapshot_id):
                gap["object_id"] = "<input_snapshot>"
        return candidate, record


def run_scenario(sessions, transfers, scenario):
    initial = None
    phase = "initial"
    try:
        with sessions.begin() as session:
            job = create_initial_job(session, scenario)
        candidate, initial = run_job(sessions, transfers, job)
        if scenario.replan is None:
            return initial
        if not initial["confirmable"]:
            return {**initial, "status": "blocked", "blocked_at": "initial", "initial_status": initial["status"]}
        phase = "confirm"
        with sessions() as session:
            confirm_candidate(session, candidate)
        phase = "replan"
        with sessions.begin() as session:
            job = create_replan_job(session, candidate, scenario)
        _, result = run_job(sessions, transfers, job)
        return {**result, "initial_status": initial["status"]}
    except (JobError, WorkspaceError, RequirementError, ItineraryError) as error:
        return {"status": "failed", "failed_at": phase, "confirmable": False,
                "conflicts": getattr(error, "body", {"detail": str(error)}),
                **({"initial_status": initial["status"]} if initial else {})}


def run_scenarios(names):
    engine = create_engine(DATABASE_URL, connect_args={"options": "-c timezone=Asia/Shanghai"})
    sessions = sessionmaker(engine, expire_on_commit=False)
    try:
        with sessions() as session:
            transfers = DistanceTransfers(session)
        return {name: run_scenario(sessions, transfers, SCENARIOS[name]) for name in names}
    finally:
        engine.dispose()
