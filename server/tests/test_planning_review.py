import pytest

from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.review import meal_coverage, review
from tests.planning_helpers import DAY, document, lunch, prepared


def solved(snapshot):
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible"
    assert review(snapshot, result.schedule)["confirmable"]
    return result.model_dump(mode="json")["schedule"]


def codes(snapshot, schedule):
    checked = review(snapshot, schedule)
    assert not checked["confirmable"]
    return {issue["code"] for issue in checked["issues"]}


@pytest.mark.parametrize("periods", [["late_night"], [], ["brunch"]])
def test_review_rechecks_regular_meal_periods(db_session, planning_catalog, periods):
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    schedule = solved(snapshot)
    for vendor in snapshot["facts"]["vendor"].values():
        vendor["meal_periods"] = periods
        vendor["meal_periods_raw"] = ["lunch"]
    assert "meal_not_authorized" in codes(snapshot, schedule)
    meal, = meal_coverage(snapshot, schedule)
    assert not meal["satisfied"] and not meal["activity_ids"]


def test_independent_review_rejects_omitted_must_and_duplicates(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")])
    schedule = solved(snapshot)
    assert "must_not_scheduled" in codes(snapshot, [])
    assert {"activity_repeated", "item_repeated", "top_level_overlap"} <= codes(snapshot, schedule + schedule)


@pytest.mark.parametrize("mutation,expected", [
    ("session_time", "session_time"), ("session_date", "session_date"),
    ("containment", "session_outside_park"), ("opening", "opening_window"),
    ("last_entry", "last_entry"), ("transition", "in_park_transition"),
])
def test_review_rechecks_raw_facts_and_park_constraints(db_session, planning_catalog, mutation, expected):
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")])
    schedule = solved(snapshot)
    park = next(row for row in schedule if row["activity_id"].startswith("visit:"))
    first = next(row for row in schedule if row["activity_id"].startswith("session:show:show1:"))
    second = next(row for row in schedule if row["activity_id"].startswith("session:show:show2:"))
    if mutation == "session_time":
        first["start"] += 1
    elif mutation == "session_date":
        snapshot["facts"]["session"]["show:show1:2026-11-17:10:00"]["business_date"] = "2026-11-16"
    elif mutation == "containment":
        park["start"] = first["end"]
    elif mutation == "opening":
        snapshot["facts"]["opening_rule"]["open:park:2026-11-17"]["opens_at"] = "2026-11-17T15:00:00+08:00"
    elif mutation == "last_entry":
        snapshot["facts"]["opening_rule"]["open:park:2026-11-17"]["last_entry_at"] = "2026-11-17T08:00:00+08:00"
    else:
        second["start"] = first["end"] + 10
    assert expected in codes(snapshot, schedule)


def test_transfer_time_is_recomputed_even_when_top_activities_do_not_overlap(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must"), ("vendor:vendor1", "must")])
    schedule = solved(snapshot)
    schedule.sort(key=lambda row: row["start"])
    duration = schedule[1]["end"] - schedule[1]["start"]
    schedule[1]["start"] = schedule[0]["end"]
    schedule[1]["end"] = schedule[1]["start"] + duration
    assert "transfer_interval" in codes(snapshot, schedule)


def test_review_does_not_trust_engine_diet_filter(db_session, planning_catalog):
    snapshot = prepared(db_session, [("vendor:vendor1", "must")])
    schedule = solved(snapshot)
    snapshot["document"]["spiciness"] = {"state": "value", "value": {"max": "none"}, "strength": "hard"}
    snapshot["facts"]["vendor"]["vendor1"]["spiciness"] = None
    assert "diet_unverified" in codes(snapshot, schedule)


def test_review_checks_entry_authorization_and_backup_independently(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "backup"), ("program:show1", "must")], document(
        entry_authorizations=[{"place_id": "park", "date": str(DAY), "for_item_id": "program:show1"}]))
    schedule = solved(snapshot)
    snapshot["document"]["entry_authorizations"]["value"] = []
    assert "entry_not_authorized" in codes(snapshot, schedule)
    snapshot = prepared(db_session, [("place:park", "must")])
    schedule = solved(snapshot)
    snapshot["entries"][0]["priority"] = "backup"
    assert "backup_used" in codes(snapshot, schedule)


def test_food_cannot_cover_meal_if_substitution_is_removed(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "must")], document(meal_authorizations=lunch(substitute="food:cake")))
    schedule = solved(snapshot)
    snapshot["document"]["meal_authorizations"]["value"]["snack_substitutions"] = []
    meal, = meal_coverage(snapshot, schedule)
    assert not meal["satisfied"] and not meal["activity_ids"]
    assert review(snapshot, schedule)["confirmable"]


@pytest.mark.parametrize("field,val,expected", [
    ("budget", {"amount_minor": 100000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total",
                "categories": ["tickets", "food", "local_transport", "lodging"]}, "budget_incomplete"),
])
def test_unknown_prices_and_walking_cannot_pass_hard_review(db_session, planning_catalog, field, val, expected):
    snapshot = prepared(db_session, [("place:park", "must")], document(**{field: {"state": "value", "value": val, "strength": "hard"}}))
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible"
    assert expected in codes(snapshot, result.schedule)


def test_system_meal_does_not_count_for_interest_group_coverage(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "want")], document(
        day_windows={"default": {"start": "12:00", "end": "13:00"}, "overrides": {}}, meal_authorizations=lunch()))
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "proven_conflict"
    assert "coverage:play" in result.conflict.constraints
    legacy = solve(PlannerInput.model_validate({**snapshot["planner_input"], "policy_version": "s18-v2"}))
    assert legacy.status == "feasible"
    assert "group_not_covered" in codes(snapshot, legacy.schedule)


def test_rest_must_be_present_and_stay_in_its_window(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "must")], document(
        rest={"needed": True, "windows": [{"start": "14:00", "end": "15:00", "duration_min": 30}]}))
    schedule = solved(snapshot)
    rest = next(row for row in schedule if row["activity_id"] == "rest:0")
    assert "rest_missing" in codes(snapshot, [row for row in schedule if row is not rest])
    rest["start"], rest["end"] = 480, 510
    assert "rest_window" in codes(snapshot, schedule)


def test_no_participating_interests_cannot_be_replaced_with_system_meals(db_session, planning_catalog):
    snapshot = prepared(db_session, [("place:park", "backup")], document(meal_authorizations=lunch()))
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible"
    assert "no_participating_interests" in codes(snapshot, result.schedule)
