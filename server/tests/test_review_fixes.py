from datetime import UTC, date, time, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from bianliang.content import models as content
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.costs import transfer_cost
from bianliang.planning.models import CandidatePlan
from bianliang.planning.review import review
from bianliang.planning.transfers import Estimate, FixtureTransferProvider, Gap
from bianliang.providers.amap import AmapTransferProvider
from tests.itinerary_helpers import BASE, confirm, lifecycle, post_event
from tests.planning_helpers import DAY, at, document, enqueue, prepared, worker
from tests.s3_helpers import BUDGET, change, patch
from tests.test_multiday_costs import price
from tests.test_workspace import OWNER


def solve_snapshot(snapshot):
    assert snapshot["planner_input"], snapshot["gaps"]
    return solve(PlannerInput.model_validate(snapshot["planner_input"]))


def hard_budget(category, cents):
    return {"state": "value", "value": {**BUDGET, "amount_minor": cents, "categories": [category]}, "strength": "hard"}


@pytest.mark.parametrize("meters", [1300, 600])
def test_walking_limit_checks_known_distance_with_unknown_leg(db_session, planning_catalog, meters):
    doc = document(walking_limit={"state": "value", "value": {"max_km": 1}, "strength": "hard"})
    provider = FixtureTransferProvider({
        ("place:start", "place:park"): Estimate(5, "walk", {"walking_m": meters}),
    }, default_minutes=5)
    snapshot = prepared(db_session, [("place:park", "must")], doc, provider)
    result = solve_snapshot(snapshot)
    assert any(row["code"] == "walking_data_missing" for row in snapshot["assumptions"])
    if meters <= 1000:
        assert result.status == "feasible"
        assert review(snapshot, result.schedule)["confirmable"]
    else:
        assert result.status == "proven_conflict"
        assert f"walking_limit:{DAY}" in result.conflict.constraints
        problem = PlannerInput.model_validate(snapshot["planner_input"])
        relaxed = solve(problem.model_copy(update={"walking_hard": False}))
        assert relaxed.status == "feasible"
        checked = review(snapshot, relaxed.schedule)
        assert not checked["confirmable"]
        assert [issue["code"] for issue in checked["issues"]] == ["walking_limit_exceeded"]


class OfflineRoutes:
    def __init__(self, *, missing=()):
        self.calls = []
        self.missing = set(missing)

    def route(self, origin, destination, mode, day, departure, **kwargs):
        self.calls.append((mode, day, departure))
        if mode in self.missing:
            return SimpleNamespace(status="timeout", snapshot_id=uuid4())
        minutes, amount, unit = {"taxi": (6, 4000, "vehicle"), "transit": (20, 200, "person"),
                                  "walk": (45, None, "person")}[mode]
        cost = {"known": amount is not None, "amount_minor": amount, "unit": unit}
        return SimpleNamespace(status="ok", snapshot_id=uuid4(), data={
            "modes": {mode: {"minutes": minutes, "distance_m": 2000, "cost": cost}},
        })


def set_endpoints(db_session, step=0.024):
    for index, identity in enumerate(["start", "park", "end"]):
        row = db_session.get(content.Place, identity)
        row.longitude, row.latitude, row.coordinate_system = 114.33 + step * index, 34.8, "gcj02"
    db_session.flush()


def test_walking_counts_as_zero_under_hard_transport_budget(db_session, planning_catalog):
    set_endpoints(db_session)
    price(planning_catalog, "park-admission", "place", "park", 2000)
    provider = AmapTransferProvider(OfflineRoutes(), departure_time=time(9))
    snapshot = prepared(db_session, [("place:park", "must")],
                        document(transport_modes=["walk"], budget=hard_budget("local_transport", 1000)), provider)
    result = solve_snapshot(snapshot)
    checked = review(snapshot, result.schedule)
    assert result.status == "feasible" and checked["confirmable"]
    assert all(leg["known_cost_minor"] == 0 for leg in snapshot["transfers"])
    assert transfer_cost(snapshot["transfers"][0], {"size": 2}) == {
        "amount_minor": 0, "unit": "person", "quantity": 2, "known": True,
    }


def test_missing_taxi_fare_remains_unknown():
    result = transfer_cost({"mode": "taxi", "source_ref": {}}, {"size": 2})
    assert result["known"] is False and result["amount_minor"] is None


def test_pruned_walking_is_retried_when_taxi_returns_no_route(db_session, planning_catalog):
    set_endpoints(db_session, step=0.04)
    amap = OfflineRoutes(missing=["taxi"])
    provider = AmapTransferProvider(amap, departure_time=time(9))
    selected = [("place:park", "must")]
    snapshot = prepared(db_session, selected, document(transport_modes=["walk", "taxi"]), provider)
    assert [mode for mode, _, _ in amap.calls] == ["taxi", "walk"] * len(snapshot["transfers"])
    assert {leg["mode"] for leg in snapshot["transfers"]} == {"walk"}
    result = solve_snapshot(snapshot)
    assert result.status == "feasible" and review(snapshot, result.schedule)["confirmable"]


@pytest.mark.parametrize("taxi_available", [True, False])
def test_pruned_walking_only_retried_on_gap(db_session, planning_catalog, taxi_available):
    set_endpoints(db_session, step=0.04)
    amap = OfflineRoutes(missing=["walk"] if taxi_available else ["taxi", "walk"])
    snapshot = prepared(db_session, [("place:park", "must")], document(transport_modes=["walk", "taxi"]),
                        AmapTransferProvider(amap, departure_time=time(9)))
    calls = [mode for mode, _, _ in amap.calls]
    if taxi_available:
        assert calls == ["taxi"] * len(snapshot["transfers"])
        assert {leg["mode"] for leg in snapshot["transfers"]} == {"taxi"}
    else:
        gaps = [gap for gap in snapshot["gaps"] if gap["field"] == "transfer"]
        assert snapshot["business_result"] == "need_facts"
        assert gaps and all(gap["requirement"] == "blocking" for gap in gaps)
        assert calls == ["taxi", "walk"] * len(gaps)


def make_confirmed(client, sessions, db_session, doc, selections, provider=None):
    with sessions.begin() as session:
        job = enqueue(session, selections, doc)
    assert worker(sessions, provider=provider).run_once(job_id=job.job_id)
    candidate = load_candidate(sessions, job.job_id)
    db_session.commit()
    version_id = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    return candidate, version_id


def load_candidate(sessions, job_id):
    with sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job_id))
        assert candidate and candidate.status == "confirmable"
        return candidate


def itinerary(client, trip_id):
    response = client.get(f"{BASE}/{trip_id}/itinerary", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def future_day():
    return date.today() + timedelta(days=10)


@pytest.mark.parametrize("finished", [True, False])
def test_prepared_replan_confirmation_checks_lifecycle(client, db_session, planning_catalog, planning_sessions,
                                                      monkeypatch, finished):
    day = future_day()
    planning_catalog.opening("park", day=day)
    candidate, version_id = make_confirmed(client, planning_sessions, db_session,
                                           document(dates={"start_date": str(day), "end_date": str(day)}),
                                           [("place:park", "must")])
    trip_id = candidate.trip_id
    lifecycle(client, trip_id, "start")
    edit = patch(client, {"trip_id": trip_id}, [change("visit_durations", {"place:park": {"minutes": 90}})])
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    replacement = load_candidate(planning_sessions, job_id)
    db_session.expire_all()
    monkeypatch.setattr("bianliang.itinerary.confirmation.current_time", lambda: at("00:00", day + timedelta(days=1)))
    if finished:
        lifecycle(client, trip_id, "finish")
        assert confirm(client, replacement, base=version_id, status=409)["detail"] == "trip_finished"
        assert itinerary(client, trip_id)["itinerary_version_id"] == version_id
    else:
        assert confirm(client, replacement, base=version_id)["itinerary_version"]["version_no"] == 2
        assert itinerary(client, trip_id)["lifecycle"] == "in_progress"


@pytest.mark.parametrize("trip_state", ["in_progress", "finished", "confirmed"])
def test_initial_generation_allowed_only_before_departure(client, db_session, planning_catalog, planning_sessions, trip_state):
    day = future_day()
    planning_catalog.opening("park", day=day)
    show = planning_catalog.show_session("show1", "10:00", "10:30", day=day)
    candidate, version_id = make_confirmed(client, planning_sessions, db_session,
                                           document(dates={"start_date": str(day), "end_date": str(day)}),
                                           [("place:park", "must"), ("program:show1", "want")])
    trip_id = candidate.trip_id
    if trip_state != "confirmed":
        lifecycle(client, trip_id, "start")
        activity = next(row for row in candidate.day["activities"] if row["kind"] == "session")
        post_event(client, candidate, activity["activity_id"], "completed", occurred_at=at("10:30", day).isoformat())
        show.business_status = "cancelled"
        show.revision += 1
        db_session.commit()
        if trip_state == "finished":
            lifecycle(client, trip_id, "finish")
    response = client.post(f"{BASE}/{trip_id}/planning-jobs", headers=OWNER,
                           json={"kind": "initial", "idempotency_key": uuid4().hex})
    if trip_state == "confirmed":
        assert response.status_code == 201, response.text
        job_id = UUID(response.json()["job"]["job_id"])
        assert worker(planning_sessions).run_once(job_id=job_id)
        replacement = load_candidate(planning_sessions, job_id)
        assert confirm(client, replacement, base=version_id)["itinerary_version"]["version_no"] == 2
    else:
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == ("trip_finished" if trip_state == "finished" else "trip_in_progress_use_replan")
        current = itinerary(client, trip_id)
        assert current["itinerary_version_id"] == version_id
        completed = next(row for row in current["day"] if row["activity_id"] == activity["activity_id"])
        assert completed["progress"]["state"] == "completed"



@pytest.mark.parametrize("shanghai_time,expected_status", [("23:59", 201), ("00:00", 409)])
def test_initial_candidate_date_uses_shanghai_midnight(client, db_session, planning_catalog, planning_sessions,
                                                       monkeypatch, shanghai_time, expected_status):
    today = DAY if expected_status == 201 else DAY + timedelta(days=1)
    monkeypatch.setattr("bianliang.itinerary.confirmation.current_time", lambda: at(shanghai_time, today).astimezone(UTC))
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = load_candidate(planning_sessions, job.job_id)
    db_session.commit()
    preview = client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER)
    assert preview.json()["confirmable"]
    result = confirm(client, candidate, status=expected_status)
    if expected_status == 201:
        assert result["itinerary_version"]["version_no"] == 1
    else:
        assert result["detail"] == "candidate_dates_passed"


