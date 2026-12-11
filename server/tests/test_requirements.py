from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from bianliang.requirements.fields import FIELD_REGISTRY
from bianliang.requirements.models import RequirementRevision
from bianliang.workspace.models import Trip
from bianliang.workflow.outcomes import field_text
from tests.s3_helpers import BUDGET, DATES, WINDOW, change, patch, requirements
from tests.test_workspace import BASE, OWNER

VALUES = {
    "day_assignments": {},
    "dates": DATES,
    "day_windows": {"default": WINDOW, "overrides": {"2026-11-18": {"start": "10:00", "end": "17:00"}}},
    "start_point": {"label": "起点", "coordinate_system": "gcj02", "lat": 34.79, "lon": 114.35},
    "end_point": {"label": "终点", "coordinate_system": "wgs84", "lat": 34.8, "lon": 114.3},
    "party": {"size": 2},
    "transport_modes": ["walk", "transit", "walk"],
    "pace": "relaxed",
    "walking_limit": {"max_km": 3},
    "rest": {"needed": True, "windows": [{"start": "13:00", "end": "14:00", "duration_min": 30}]},
    "free_days": ["2026-11-18"],
    "play_eat_focus": "eat",
    "spiciness": {"max": "none"},
    "taste_preferences": ["咸鲜", "甜"],
    "dietary_exclusions": [{"text": "花生过敏", "tag": "peanut"}],
    "meal_authorizations": {"meals": [{"date": "2026-11-18", "meal": "lunch", "window": WINDOW, "stay_min": 40}], "snack_substitutions": []},
    "budget": BUDGET,
    "crowd_preferences": {"avoid_crowds": True, "avoid_queues": False},
    "visit_durations": {"place:p1": {"minutes": 180}},
    "entry_authorizations": [{"place_id": "p1", "date": "2026-11-17", "for_item_id": "program:pr1"}],
    "session_preferences": {},
}


@pytest.fixture
def dated_trip(client, s3_trip):
    patch(client, s3_trip, [change("dates", DATES)])
    return s3_trip


def test_empty_document_contains_every_registered_field_and_five_key_gaps(client, s3_trip):
    result = requirements(client, s3_trip)
    assert set(result["fields"]) == set(FIELD_REGISTRY) == set(VALUES)
    assert all(value == {"state": "unset", "value": None, "strength": None, "provenance": None, "updated_revision": 0}
               for value in result["fields"].values())
    assert result["revision"] == 0 and result["open_questions"] == result["needs_recheck"] == []
    assert result["missing_key_requirements"] == ["dates", "start_point", "end_point", "party", "budget"]
    assert result["missing_key_requirements"] == s3_trip["requirements"]["missing_key_requirements"]
    assert result["default_values"] == {
        "day_windows": {"default": {"start": "09:00", "end": "21:30"}, "overrides": {}},
        "transport_modes": ["walk", "taxi"],
    }


@pytest.mark.parametrize("name", VALUES)
def test_each_field_accepts_its_value_and_keeps_provenance(client, dated_trip, name):
    value = {"start_date": "2026-11-17", "end_date": "2026-11-18"} if name == "dates" else VALUES[name]
    result = patch(client, dated_trip, [change(name, value, provenance={"channel": "voice", "quote": "明确表达"})])
    field = result["fields"][name]
    assert field["state"] == "value" and field["provenance"] == {"channel": "voice", "quote": "明确表达"}
    assert field["updated_revision"] == result["revision"]
    assert field["strength"] == ("soft" if FIELD_REGISTRY[name].strength == "soft" else None)
    if name == "party":
        assert field["value"] == {"size": 2, "breakdown": None}
    if name == "transport_modes":
        assert field["value"] == ["walk", "transit"]
    assert result["rejected"] == []


@pytest.mark.parametrize("meal_name", ["breakfast", "lunch", "dinner"])
def test_meal_authorizations_accept_only_regular_meal_names(client, dated_trip, meal_name):
    result = patch(client, dated_trip, [change("meal_authorizations", {
        "meals": [{"date": "2026-11-18", "meal": meal_name, "window": WINDOW, "stay_min": 40}],
        "snack_substitutions": [],
    })])
    assert result["rejected"] == []
    assert result["fields"]["meal_authorizations"]["value"]["meals"][0]["meal"] == meal_name


@pytest.mark.parametrize("name", VALUES)
def test_unlimited_rules_are_per_field(client, s3_trip, name):
    allowed = FIELD_REGISTRY[name].allow_unlimited
    result = patch(client, s3_trip, [change(name, state="unlimited")], status=200 if allowed else 422)
    if allowed:
        assert result["fields"][name]["state"] == "unlimited"
        assert name not in result["missing_key_requirements"]
    else:
        assert result["rejected"][0]["reason"] == "unlimited_not_allowed"
        assert requirements(client, s3_trip)["revision"] == 0


def test_open_endpoints_are_filled_until_explicitly_unset(client, s3_trip):
    labels = {"start_point": "起点：从首个景点开始游玩", "end_point": "终点：在最后一个景点结束"}
    result = patch(client, s3_trip, [change(name, state="unlimited") for name in labels])
    for name, label in labels.items():
        field = result["fields"][name]
        assert field["state"] == "unlimited" and field["value"] is None
        assert field_text(name, field) == label
    assert labels.keys().isdisjoint(result["missing_key_requirements"])
    cleared = patch(client, s3_trip, [change(name, state="unset") for name in labels])
    assert labels.keys() <= set(cleared["missing_key_requirements"])


@pytest.mark.parametrize("name", VALUES)
@pytest.mark.parametrize("strength", [None, "soft", "hard"])
def test_strength_rules_for_every_field(client, dated_trip, name, strength):
    spec = FIELD_REGISTRY[name]
    allowed = strength is None or spec.strength == "variable" or (spec.strength == "soft" and strength == "soft")
    result = patch(client, dated_trip, [change(name, VALUES[name], strength=strength)], status=200 if allowed else 422)
    if allowed:
        assert result["fields"][name]["strength"] == ("soft" if spec.strength == "soft" else strength)
    else:
        assert result["rejected"][0]["reason"] == "invalid_strength"


@pytest.mark.parametrize("name", VALUES)
def test_fields_can_be_explicitly_unset(client, dated_trip, name):
    patch(client, dated_trip, [change(name, VALUES[name])])
    result = patch(client, dated_trip, [change(name, state="unset")])
    assert result["fields"][name]["state"] == "unset"
    assert result["fields"][name]["value"] is result["fields"][name]["strength"] is None
    if FIELD_REGISTRY[name].key:
        assert name in result["missing_key_requirements"]



@pytest.mark.parametrize(("point", "missing"), [
    ({"label": "开封站", "coordinate_system": "unknown"}, True),
    ({"label": "开封站", "coordinate_system": "gcj02", "lat": 34.77, "lon": 114.35}, False),
    ({"label": "园门", "place_id": "p1", "coordinate_system": "unknown"}, False),
])
@pytest.mark.parametrize("name", ["start_point", "end_point"])
def test_endpoint_named_without_location_is_still_missing(client, dated_trip, imported_data, name, point, missing):
    # 12-07: “从开封站出发”只存了名字，页面和小汴梁都说条件已齐，规划跑完才报缺起点。
    result = patch(client, dated_trip, [change(name, point)])
    assert result["fields"][name]["state"] == "value" and result["fields"][name]["value"]["label"] == point["label"]
    assert (name in result["missing_key_requirements"]) is missing


INVALID_VALUES = [
    ("dates", {"start_date": "2026-11-17", "end_date": "2026-11-20"}, "invalid_date_range"),
    ("dates", {"start_date": "2026-11-18", "end_date": "2026-11-17"}, "invalid_date_range"),
    ("dates", {"start_date": "tomorrow", "end_date": "2026-11-17"}, "invalid_value"),
    ("dates", {"start_date": 0, "end_date": "2026-11-17"}, "invalid_value"),
    ("day_windows", {"default": {"start": "22:00", "end": "02:00"}}, "window_crosses_midnight"),
    ("day_windows", {"default": {"start": "09:00", "end": "09:00"}}, "window_crosses_midnight"),
    ("day_windows", {"default": {"start": "9:00", "end": "24:00"}}, "invalid_value"),
    ("day_windows", {"default": WINDOW, "overrides": {"2026-11-20": WINDOW}}, "outside_dates"),
    ("day_windows", {"default": WINDOW, "overrides": {"bad-date": WINDOW}}, "invalid_value"),
    ("start_point", {"label": "位置", "coordinate_system": "gcj02", "lat": 30}, "coordinates_need_pair"),
    ("end_point", {"label": "位置", "coordinate_system": "gcj02", "lon": 114}, "coordinates_need_pair"),
    ("start_point", {"label": "位置", "coordinate_system": "gcj02", "lat": 91, "lon": 114}, "invalid_value"),
    ("end_point", {"label": "位置", "coordinate_system": "gcj02", "lat": 30, "lon": 181}, "invalid_value"),
    ("start_point", {"label": "位置", "coordinate_system": "other"}, "invalid_value"),
    ("end_point", {"label": "位置", "coordinate_system": "unknown", "place_id": "missing"}, "unknown_place"),
    ("party", {"size": 0}, "invalid_value"), ("party", {"size": 21}, "invalid_value"),
    ("party", {"size": True}, "invalid_value"), ("party", {"size": "2"}, "invalid_value"),
    ("party", {"size": 2, "breakdown": {"adult": 1}}, "party_breakdown_mismatch"),
    # 学生算在成人或儿童里，不单独占人数。
    ("party", {"size": 2, "breakdown": {"adult": 1, "student": 1}}, "party_breakdown_mismatch"),
    ("party", {"size": 2, "breakdown": {"adult": 1, "senior": 1, "student": 2}}, "party_students_exceed"),
    ("party", {"size": 2, "breakdown": {"adult": 3, "child": -1}}, "invalid_value"),
    ("transport_modes", [], "invalid_value"), ("transport_modes", ["flight"], "invalid_value"),
    ("transport_modes", "walk", "invalid_value"),
    ("pace", "easy", "invalid_value"), ("pace", {"max_km": 3}, "invalid_value"),
    ("walking_limit", {"max_km": 0}, "invalid_value"), ("walking_limit", {"max_km": -2}, "invalid_value"),
    ("walking_limit", {"max_km": "3"}, "invalid_value"), ("walking_limit", "relaxed", "invalid_value"),
    ("rest", {"needed": "false", "windows": []}, "invalid_value"),
    ("rest", {"needed": False, "windows": [{"start": "12:00", "end": "13:00", "duration_min": 20}]}, "rest_windows_not_allowed"),
    ("rest", {"needed": True, "windows": [{"start": "12:00", "end": "13:00", "duration_min": 0}]}, "invalid_value"),
    ("rest", {"needed": True, "windows": [{"start": "12:00", "end": "11:00", "duration_min": 20}]}, "window_crosses_midnight"),
    ("play_eat_focus", "both", "invalid_value"),
    ("spiciness", {"max": "unknown"}, "invalid_value"), ("spiciness", {}, "invalid_value"),
    ("taste_preferences", ["x"] * 21, "invalid_value"), ("taste_preferences", ["x" * 41], "invalid_value"),
    ("taste_preferences", [False], "invalid_value"),
    ("dietary_exclusions", [{"text": "x"}] * 21, "invalid_value"),
    ("dietary_exclusions", [{"tag": "allergy"}], "invalid_value"),
    ("meal_authorizations", {"meals": [{"date": "2026-11-20", "meal": "lunch"}]}, "outside_dates"),
    ("meal_authorizations", {"meals": [{"date": "2026-11-18", "meal": "snack"}]}, "invalid_value"),
    ("meal_authorizations", {"meals": [{"date": "2026-11-18", "meal": "late_night"}]}, "invalid_value"),
    ("meal_authorizations", {"meals": [{"date": "2026-11-18", "meal": "午餐"}]}, "invalid_value"),
    ("meal_authorizations", {"meals": [], "snack_substitutions": [{"date": "2026-11-18", "meal": "late_night", "item_id": "food:f1"}]}, "invalid_value"),
    ("meal_authorizations", {"meals": [{"date": "2026-11-18", "meal": "lunch", "stay_min": 0}]}, "invalid_value"),
    ("meal_authorizations", {"meals": [], "snack_substitutions": [{"date": "2026-11-18", "meal": "lunch", "item_id": "food:f1"}]}, "substitution_needs_meal"),
    ("budget", {**BUDGET, "amount_minor": 0}, "invalid_value"),
    ("budget", {**BUDGET, "amount_minor": True}, "invalid_value"),
    ("budget", {**BUDGET, "currency": "USD"}, "unsupported_currency"),
    ("budget", {**BUDGET, "per": "unknown"}, "invalid_value"),
    ("budget", {**BUDGET, "period": "month"}, "invalid_value"),
    ("budget", {**BUDGET, "mode": "unknown"}, "invalid_value"),
    ("budget", {**BUDGET, "categories": []}, "invalid_value"),
    ("budget", {**BUDGET, "categories": ["unknown"]}, "invalid_value"),
    ("crowd_preferences", {"avoid_crowds": "unknown", "avoid_queues": False}, "invalid_value"),
    ("crowd_preferences", {"avoid_queues": 1}, "invalid_value"),
]


@pytest.mark.parametrize(("name", "value", "reason"), INVALID_VALUES)
def test_invalid_field_values_are_rejected_with_reason_and_no_write(client, dated_trip, db_session, name, value, reason):
    before = requirements(client, dated_trip)
    result = patch(client, dated_trip, [change(name, value)], status=422)
    assert result["detail"] == "no_valid_changes" and result["rejected"][0]["reason"] == reason
    assert requirements(client, dated_trip) == before
    assert db_session.scalar(select(func.count()).select_from(RequirementRevision)) == 1


@pytest.mark.parametrize("days", [1, 2, 3])
def test_one_to_three_day_boundaries(client, s3_trip, days):
    value = {"start_date": "2026-11-17", "end_date": f"2026-11-{16 + days}"}
    result = patch(client, s3_trip, [change("dates", value)])
    assert result["fields"]["dates"]["value"] == value


@pytest.mark.parametrize(("name", "value", "reason"), [
    ("day_windows", {"default": WINDOW, "overrides": {"2026-11-17": WINDOW}}, "overrides_need_dates"),
    ("meal_authorizations", {"meals": []}, "needs_dates"),
])
def test_dependent_values_need_dates(client, s3_trip, name, value, reason):
    assert patch(client, s3_trip, [change(name, value)], status=422)["rejected"][0]["reason"] == reason


def test_dates_are_applied_before_dependencies_and_latest_duplicate_wins(client, s3_trip):
    result = patch(client, s3_trip, [change("meal_authorizations", VALUES["meal_authorizations"]),
        change("dates", {"start_date": "2026-11-17", "end_date": "2026-11-17"}),
        change("day_windows", VALUES["day_windows"]), change("dates", DATES), change("party", {"size": 1}), change("party", {"size": 2})])
    assert len(result["applied"]) == 4 and result["rejected"] == []
    assert result["fields"]["party"]["value"]["size"] == 2
    result = patch(client, s3_trip, [change("party", {"size": 3}), change("party", {"size": 0})], status=422)
    assert len(result["rejected"]) == 1 and requirements(client, s3_trip)["fields"]["party"]["value"]["size"] == 2


def test_dates_change_preserves_outside_entries_as_gaps_until_replaced(client, dated_trip):
    result = patch(client, dated_trip, [change("day_windows", VALUES["day_windows"]), change("meal_authorizations", VALUES["meal_authorizations"])])
    old_windows, old_meals = result["fields"]["day_windows"], result["fields"]["meal_authorizations"]
    result = patch(client, dated_trip, [change("dates", {"start_date": "2026-11-19", "end_date": "2026-11-19"})])
    expected = [{"field": "day_windows", "reason": "outside_dates"}, {"field": "meal_authorizations", "reason": "outside_dates"}]
    assert result["needs_recheck"] == expected
    assert result["fields"]["day_windows"] == old_windows and result["fields"]["meal_authorizations"] == old_meals
    assert "meal_authorizations" in result["missing_key_requirements"]
    assert "day_windows" not in result["missing_key_requirements"]
    assert requirements(client, dated_trip)["needs_recheck"] == expected
    assert patch(client, dated_trip, [change("pace", "more")])["needs_recheck"] == expected
    trip_view = client.get(f"{BASE}/{dated_trip['trip_id']}", headers=OWNER).json()
    assert "day_windows" not in trip_view["requirements"]["missing_key_requirements"]
    result = patch(client, dated_trip, [change("day_windows", {"default": WINDOW}), change("meal_authorizations", state="unlimited")])
    assert result["needs_recheck"] == []
    assert "day_windows" not in result["missing_key_requirements"] and "meal_authorizations" not in result["missing_key_requirements"]


def test_partial_adoption_history_and_noop_revision_semantics(client, s3_trip, db_session):
    result = patch(client, s3_trip, [change("party", {"size": 2}), change("transport_modes", ["transit"]),
                                   change("budget", BUDGET), change("walking_limit", {"max_km": 0})])
    assert result["revision"] == 1 and len(result["applied"]) == 3 and len(result["rejected"]) == 1
    path = f"{BASE}/{s3_trip['trip_id']}/requirements/revisions/1"
    history = client.get(path, headers=OWNER).json()
    assert history["base_revision_no"] == 0 and history["document"] == result["fields"]
    assert history["changes"] == result["applied"] and history["rejected"] == result["rejected"]
    no_change = patch(client, s3_trip, [change("party", {"size": 2}, provenance={"channel": "voice", "quote": "还是两人"})])
    assert no_change["revision"] == 1 and no_change["fields"] == result["fields"]
    assert no_change["applied"][0]["updated_revision"] == 1
    assert db_session.scalar(select(func.count()).select_from(RequirementRevision)) == 1
    newer = patch(client, s3_trip, [change("party", {"size": 2}), change("pace", "relaxed")])
    assert newer["revision"] == 2 and newer["fields"]["party"]["updated_revision"] == 1
    assert newer["fields"]["pace"]["updated_revision"] == 2
    assert client.get(path, headers=OWNER).json() == history


@pytest.mark.parametrize(("raw", "reason"), [
    ({"field": "not_registered", "state": "value", "value": 1}, "unknown_field"),
    (False, "invalid_change"),
    (change("party", {"size": 2}, state="unknown"), "invalid_state"),
    (change("party"), "value_required"),
    (change("budget", 1, state="unlimited"), "value_must_be_null"),
    (change("budget", state="unset", strength="soft"), "invalid_strength"),
    (change("pace", "more", strength="unknown"), "invalid_strength"),
    ({"field": "party", "state": "value", "value": {"size": 2}}, "invalid_provenance"),
    (change("party", {"size": 2}, provenance={"channel": "auto"}), "invalid_provenance"),
    (change("party", {"size": 2}, provenance={"channel": "text", "quote": 4}), "invalid_provenance"),
    (change("party", {"size": 2}, provenance={"channel": "card"}), "card_channel_reserved"),
    (change("party", {"size": 2}, provenance={"channel": "text", "question_id": str(uuid4())}), "invalid_provenance"),
    (change("party", {"size": 2}, updated_revision=999), "invalid_change"),
])
def test_invalid_item_envelopes_do_not_poison_other_changes(client, s3_trip, raw, reason):
    result = patch(client, s3_trip, [raw, change("transport_modes", ["walk"])])
    assert len(result["applied"]) == len(result["rejected"]) == 1
    assert result["rejected"][0]["reason"] == reason


def test_all_invalid_and_empty_changes_do_not_create_a_revision(client, s3_trip, db_session):
    patch(client, s3_trip, [], status=422)
    patch(client, s3_trip, [change("party", {"size": 0})], status=422)
    assert requirements(client, s3_trip)["revision"] == 0
    assert db_session.get(Trip, UUID(s3_trip["trip_id"])).requirement_revision == 0
    assert db_session.scalar(select(func.count()).select_from(RequirementRevision)) == 0


def test_place_references_and_food_vendor_substitutions(client, dated_trip, imported_data):
    for name in ("start_point", "end_point"):
        result = patch(client, dated_trip, [change(name, {"label": "园门", "place_id": "p1", "coordinate_system": "unknown"})])
        assert result["fields"][name]["value"]["place_id"] == "p1"
    for item_id in ("food:f1", "vendor:v1", "place:p1", "missing"):
        value = {"meals": [{"date": "2026-11-18", "meal": "lunch"}],
                 "snack_substitutions": [{"date": "2026-11-18", "meal": "lunch", "item_id": item_id}]}
        result = patch(client, dated_trip, [change("meal_authorizations", value)], status=200 if item_id in ("food:f1", "vendor:v1") else 422)
        if item_id in ("place:p1", "missing"):
            assert result["rejected"][0]["reason"] == "invalid_snack_item"


def test_party_breakdown_is_explicit_and_pace_never_becomes_walking_limit(client, s3_trip):
    result = patch(client, s3_trip, [change("party", {"size": 2, "breakdown": {"adult": 1, "child": 1}}), change("pace", "relaxed")])
    assert result["fields"]["party"]["value"]["breakdown"]["adult"] == 1
    assert result["fields"]["walking_limit"]["state"] == "unset"


def test_revision_conflict_and_history_not_found(client, s3_trip):
    patch(client, s3_trip, [change("party", {"size": 2})])
    assert patch(client, s3_trip, [change("pace", "more")], revision=0, status=409) == {"detail": "revision_conflict", "current_revision": 1}
    response = client.get(f"{BASE}/{s3_trip['trip_id']}/requirements/revisions/2", headers=OWNER)
    assert response.status_code == 404 and response.json() == {"detail": "revision_not_found"}


@pytest.mark.parametrize("operation", ["UPDATE requirement_revisions SET document='{}'::jsonb", "DELETE FROM requirement_revisions"])
def test_requirements_are_immutable_in_database(client, s3_trip, db_session, operation):
    result = patch(client, s3_trip, [change("party", {"size": 2})])
    with pytest.raises(IntegrityError, match="immutable"), db_session.begin_nested():
        db_session.execute(text(operation))
    assert requirements(client, s3_trip)["fields"] == result["fields"]
