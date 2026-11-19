from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from ortools.sat.python import cp_model

from bianliang.content import models as content
from bianliang.planner.contract import PlannerInput
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import solve
from bianliang.planning.facts import load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review, meal_coverage
from bianliang.planning.transfers import FixtureTransferProvider
from tests.planning_helpers import DAY, document, entries
from tests.test_planner import activity, problem


def overnight(night=DAY, place="start", amount=40000):
    return {"night_date": str(night), "kind": "custom_location", "booked": False,
            "place": {"place_id": place, "label": "Hotel", "coordinate_system": "unknown"},
            "quote": {"amount_minor": amount, "known": amount is not None, "unit": "room_night"}}


def trip_document(count=2, **kwargs):
    return document(dates={"start_date": str(DAY), "end_date": str(DAY + timedelta(days=count - 1))}, **kwargs)


def trip_prepared(session, selections, doc=None, *, nights=None, commitments=None, provider=None, **kwargs):
    selected = entries(session, selections)
    groups = sorted({entry["interest_group"] for entry in selected if entry["priority"] != "backup"})
    return prepare(str(uuid4()), selected, doc or trip_document(), groups, DAY, load_facts(session),
                   provider or FixtureTransferProvider(default_minutes=5),
                   lodging={"overnights": nights or [], "commitments": commitments or []}, **kwargs)


def solved(snapshot):
    assert snapshot["business_result"] is None, snapshot["gaps"]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible"
    assert review(snapshot, result.schedule)["confirmable"], review(snapshot, result.schedule)
    return result


@pytest.mark.parametrize("count,present,missing", [(2, [], [str(DAY)]), (3, [overnight()], [str(DAY + timedelta(days=1))])])
def test_missing_overnights_are_user_information_with_exact_nights(db_session, planning_catalog, count, present, missing):
    snapshot = trip_prepared(db_session, [("place:park", "must")], trip_document(count), nights=present)
    assert snapshot["business_result"] == "need_user_info" and snapshot["planner_input"] is None
    need = next(row for row in snapshot["needs"] if row["field"] == "overnights")
    assert need["nights"] == missing


def test_two_days_use_overnight_endpoints_date_rules_and_daily_overrides(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    db_session.delete(db_session.get(content.OpeningRule, f"open:otherpark:{DAY}"))
    planning_catalog.opening("otherpark", day=second)
    snapshot = trip_prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("place:otherpark", "must")],
                             trip_document(day_windows={"default": {"start": "09:00", "end": "18:00"},
                                                       "overrides": {str(second): {"start": "12:00", "end": "16:00"}}}),
                             nights=[overnight(place="end")])
    result = solved(snapshot)
    days = candidate_days(snapshot, result.schedule)
    assert days[0]["start"]["place_id"] == "start" and days[0]["end"]["place_id"] == "end"
    assert days[1]["start"] == days[0]["end"] and days[1]["end"]["place_id"] == "end"
    dates_by_item = {row["item_id"]: day["date"] for day in days for row in day["activities"]}
    assert dates_by_item == {"place:park": str(DAY), "program:show1": str(DAY), "place:otherpark": str(second)}
    assert all(row["start"] >= 720 and row["end"] <= 960 for row in days[1]["activities"])
    assert snapshot["planner_input"]["policy_version"] == "s19-v1"
    forged = [row.model_dump(mode="json") for row in result.schedule]
    forged[-1]["date"] = str(DAY)
    assert "activity_date" in {row["code"] for row in review(snapshot, forged)["issues"]}


def joint_problem(count=4):
    dates = [DAY + timedelta(days=index) for index in range(3)]
    base = problem().model_dump(mode="json")
    days = [{**base["day"], "date": str(day), "window_end": 600} for day in dates]
    activities = [activity(f"{index}:{day}", 60, item_id=f"item:{index}", satisfies_items=[f"item:{index}"],
                           date=str(day), latest_end=600) for day in dates for index in range(count)]
    return problem(activities, day=days[0], days=days)


def test_three_days_use_three_circuits_and_one_global_infeasibility_proof(monkeypatch):
    circuits = []
    original = cp_model.CpModel.add_circuit

    def record(self, arcs):
        circuits.append(arcs)
        return original(self, arcs)

    monkeypatch.setattr(cp_model.CpModel, "add_circuit", record)
    result = solve(joint_problem())
    assert len(circuits) == 3 and result.status == "proven_conflict"
    assert result.conflict.explanation_facts["joint_days"] == 3
    assert result.conflict.explanation_facts["all_day_assignments"] is True
    assert result.conflict.explanation_facts["available_window_min"] == 180
    assert result.conflict.explanation_facts["must_min_duration_sum"] == 240


def test_must_once_want_at_most_once_across_all_days_and_tiny_limit_is_not_proof():
    request = joint_problem(3)
    result = solve(request)
    assert result.status == "feasible" and len(result.schedule) == 3
    assert len({row.date for row in result.schedule}) == 3
    request.interests[0].priority = "want"
    result = solve(request)
    assert len(result.schedule) == 3
    request.budget.max_seconds = 1e-9
    unfinished = solve(request)
    assert unfinished.status == "not_found_yet" and unfinished.conflict is None


def test_day_coverage_does_not_trade_away_a_wanted_session():
    first, second = str(DAY), str(DAY + timedelta(days=1))
    day = problem().model_dump(mode="json")["day"]
    activities = [activity("other-visit", date=first),
                  activity("park-first", kind="park_visit", item_id="park", satisfies_items=["park"], date=first),
                  activity("park-second", kind="park_visit", item_id="park", satisfies_items=["park"], date=second),
                  activity("show", 30, kind="session", parent_activity_id="park-first", date=first,
                           fixed_start=660, fixed_end=690)]
    request = problem(activities, priorities={"show": "want"}, days=[day, {**day, "date": second}])
    result = solve(request)
    assert result.stop_reason == "optimal"
    assert {row.activity_id for row in result.schedule} == {"other-visit", "park-first", "show"}
    assert {row.date for row in result.schedule} == {DAY}
    assert POLICY.empty_interest_day_weight == 1


def test_engine_contract_cannot_add_fourth_day_or_use_nonconsecutive_days():
    request = joint_problem().model_dump(mode="json")
    with pytest.raises(ValidationError):
        PlannerInput.model_validate({**request, "days": request["days"] + [{**request["day"], "date": "2026-11-20"}]})
    with pytest.raises(ValidationError):
        PlannerInput.model_validate({**request, "days": [request["day"], request["days"][2]]})
    request["activities"][0]["date"] = "2026-11-20"
    with pytest.raises(ValidationError):
        PlannerInput.model_validate(request)


@pytest.mark.parametrize("in_basket", [True, False])
def test_booked_session_is_required_on_its_date_and_other_sessions_are_removed(db_session, planning_catalog, in_basket):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("park", day=second)
    selected = planning_catalog.show_session("show1", "14:00", "14:30", day=second)
    planning_catalog.show_session("show1", "16:00", "16:30", day=second)
    selections = [("place:park", "must")] + ([("program:show1", "want")] if in_basket else [])
    commitment = {"commitment_id": str(uuid4()), "kind": "booked_session", "item_id": "program:show1",
                  "session_id": selected.session_id, "date": str(second)}
    snapshot = trip_prepared(db_session, selections, nights=[overnight()], commitments=[commitment])
    result = solved(snapshot)
    sessions = [row for row in snapshot["activities"] if row["kind"] == "session"]
    assert len(sessions) == 1 and sessions[0]["date"] == str(second)
    assert any(row.activity_id == sessions[0]["activity_id"] and row.date == second for row in result.schedule)
    omitted = [row for row in result.schedule if row.activity_id != sessions[0]["activity_id"]]
    assert "commitment_not_scheduled" in {row["code"] for row in review(snapshot, omitted)["issues"]}
    snapshot["commitments"][0]["date"] = str(DAY)
    assert "commitment_mismatch" in {row["code"] for row in review(snapshot, result.schedule)["issues"]}


def test_meals_and_rests_are_generated_and_reviewed_for_each_date(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    meal = lambda day: {"date": str(day), "meal": "lunch", "window": {"start": "12:00", "end": "14:00"}, "stay_min": 45}
    doc = trip_document(meal_authorizations={"meals": [meal(DAY), meal(second)], "snack_substitutions": []},
                        rest={"needed": True, "windows": [{"start": "15:00", "end": "16:00", "duration_min": 30}]})
    snapshot = trip_prepared(db_session, [("place:park", "must")], doc, nights=[overnight()])
    result = solved(snapshot)
    assert len(snapshot["planner_input"]["rests"]) == 2
    assert all(row["satisfied"] for row in meal_coverage(snapshot, result.schedule))
    assert {row["date"] for row in meal_coverage(snapshot, result.schedule)} == {str(DAY), str(second)}


@pytest.mark.parametrize("status", ["ok", "out_of_range", "unavailable"])
def test_weather_failure_is_daily_explanation_and_never_cancels_must(db_session, planning_catalog, status):
    from datetime import UTC, datetime
    from bianliang.providers.schemas import ProviderResult

    origin = db_session.get(content.Place, "start")
    origin.latitude, origin.longitude, origin.coordinate_system = 34.8, 114.3, "gcj02"
    db_session.flush()
    calls = []

    class Weather:
        def qweather_daily(self, lon, lat, day):
            calls.append((lon, lat, day))
            return ProviderResult(provider="qweather", capability="weather_daily", params={"date": str(day)},
                                  status=status, data={"text_day": "大雨"} if status == "ok" else None,
                                  fetched_at=datetime.now(UTC), valid_until=None,
                                  source={"name": "fixture", "endpoint_path": "/fixture"}, error=None,
                                  from_cache=False, snapshot_id=uuid4(), reason=status if status != "ok" else None)

    snapshot = trip_prepared(db_session, [("place:park", "must")], nights=[overnight()], weather=Weather())
    result = solved(snapshot)
    assert len(calls) == len(snapshot["weather"]) == 2
    assert all(row["reason"] == (status if status != "ok" else None) for row in snapshot["weather"])
    assert sum(row["code"] == "weather_unavailable" for row in snapshot["assumptions"]) == (2 if status != "ok" else 0)
    assert any(row.activity_id.startswith("visit:place:park") for row in result.schedule)


def test_booked_activity_cannot_be_moved_to_a_day_with_available_opening_rules(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    commitment = {"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "place:park", "date": str(second)}
    snapshot = trip_prepared(db_session, [("place:park", "must")], nights=[overnight()], commitments=[commitment])
    assert snapshot["business_result"] == "need_facts"
    assert any(row["field"] == "commitments" and row["requirement"] == "blocking" for row in snapshot["gaps"])
    planning_catalog.opening("park", day=second)
    snapshot = trip_prepared(db_session, [("place:park", "must")], nights=[overnight()], commitments=[commitment])
    result = solved(snapshot)
    assert len(result.schedule) == 1 and result.schedule[0].date == second
