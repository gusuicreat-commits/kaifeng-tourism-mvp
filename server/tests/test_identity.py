from datetime import date

import pytest

from bianliang.planning import identity
from bianliang.planning.replan import protect_and_rename


FIRST = date(2026, 11, 28)
SECOND = date(2026, 11, 29)
REGULAR = {"basis": "regular", "rule_id": "regular"}
DATED = {"basis": "dated", "rule_id": "dated-first"}
PARK = "visit:place:park:open:park:2026-11-17"
SHOW = "show:show1:2026-11-17:10:00"
LUNCH = "meal:2026-11-28:lunch"


@pytest.mark.parametrize(("constructor", "args", "expected"), [
    (identity.visit_id, ("place:park", DATED, FIRST), "visit:place:park:dated-first"),
    (identity.visit_id, ("place:park", REGULAR, FIRST), "visit:place:park:regular:2026-11-28"),
    (identity.visit_id, ("place:park", REGULAR, SECOND), "visit:place:park:regular:2026-11-29"),
    (identity.nested_visit_id, ("visit:place:spot:open:spot:2026-11-17", PARK),
     "visit:place:spot:open:spot:2026-11-17:in:visit:place:park:open:park:2026-11-17"),
    (identity.entry_id, ("program:show1", SHOW, "open:park:2026-11-17"),
     "entry:program:show1:show:show1:2026-11-17:10:00:open:park:2026-11-17"),
    (identity.session_id, (SHOW, PARK), "session:show:show1:2026-11-17:10:00:visit:place:park:open:park:2026-11-17"),
    (identity.session_id, (SHOW, None), "session:show:show1:2026-11-17:10:00:standalone"),
    (identity.eat_id, ("vendor:vendor1", "vendor1", DATED, FIRST), "eat:vendor:vendor1:vendor1:dated-first"),
    (identity.eat_id, ("vendor:vendor1", "vendor1", DATED, FIRST, "lunch"), "eat:vendor:vendor1:vendor1:dated-first:lunch"),
    (identity.eat_id, ("vendor:vendor1", "vendor1", REGULAR, FIRST), "eat:vendor:vendor1:vendor1:regular:2026-11-28"),
    (identity.eat_id, ("vendor:vendor1", "vendor1", REGULAR, FIRST, "lunch"), "eat:vendor:vendor1:vendor1:regular:2026-11-28:lunch"),
    (identity.system_meal_id, (LUNCH, "vendor1", "dated-first", "food_wb_000001"),
     "system:meal:2026-11-28:lunch:vendor1:dated-first:food_wb_000001"),
    (identity.in_park_meal_id, (LUNCH, "visit:place:park:open:park:2026-11-28"),
     "system:meal:2026-11-28:lunch:in_park:visit:place:park:open:park:2026-11-28"),
])
def test_preparation_ids_match_main(constructor, args, expected):
    assert constructor(*args) == expected


@pytest.mark.parametrize(("multiday", "expected"), [(False, "rest:0"), (True, "rest:2026-11-17:0")])
def test_explicit_rest_ids_match_main(multiday, expected):
    result = identity.rest_id(0, date(2026, 11, 17), multiday=multiday)
    assert result == expected
    assert not identity.is_default_rest_id(result)
    assert identity.is_default_rest_id("rest:default:2026-11-17:0")


def activity(activity_id, kind="visit", day=FIRST, **changes):
    return {"activity_id": activity_id, "kind": kind, "date": str(day), "item_id": "item",
            "parent_activity_id": None, **changes}


def match(row, original, *, detail=None, details=None, mapping=None, used=(), incoming=(), previous_dishes=None):
    return identity.previous_match(row, detail or {}, original, details or {}, mapping or {},
                                   set(used), set(incoming), previous_dishes or {})


@pytest.mark.parametrize("kind", ["visit", "park_visit", "food", "session"])
def test_previous_nonmeal_prefers_same_date_then_original_order(kind):
    row = activity("new", kind)
    session_detail = {"session_id": SHOW} if kind == "session" else {}
    earlier = activity("other-day", kind, SECOND)
    same_day = activity("same-day", kind)
    another_same_day = activity("same-day-later", kind)
    not_same_item = activity("another-item", kind, item_id="other")
    not_same_kind = activity("another-kind", "rest")
    details = {old["activity_id"]: session_detail
               for old in (earlier, same_day, another_same_day, not_same_item, not_same_kind)}
    assert match(row, [not_same_item, not_same_kind], detail=session_detail, details=details) is None
    assert match(row, [earlier], detail=session_detail, details=details) is earlier
    original = [not_same_item, not_same_kind, earlier, same_day, another_same_day]
    assert match(row, original, detail=session_detail, details=details) is same_day


def test_previous_session_requires_the_same_performance():
    row = activity("new", "session")
    old = activity("old", "session")
    assert match(row, [old], detail={"session_id": SHOW}, details={"old": {"session_id": "another-show"}}) is None


def test_previous_in_park_meal_requires_same_date_parent_and_needs():
    row = activity("new", "meal", item_id=None, parent_activity_id="new-park", satisfies_meals=[LUNCH])
    old = activity("old", "meal", item_id=None, parent_activity_id="saved-park", satisfies_meals=[LUNCH])
    mismatches = [{**old, "date": str(SECOND)}, {**old, "parent_activity_id": "other-park"},
                  {**old, "satisfies_meals": ["meal:2026-11-28:dinner"]}]
    mapping = {"new-park": "saved-park"}
    assert match(row, mismatches, mapping=mapping) is None
    assert match(row, [*mismatches, old], mapping=mapping) is old
    assert match(row, [old], mapping=mapping, used={"old"}) is None


def test_incoming_park_meal_can_keep_its_own_id_and_other_meals_can_reuse_an_id_once():
    park = activity("new-park", "park_visit")
    old_park = activity("saved-park", "park_visit")
    fields = {"item_id": None, "satisfies_meals": [LUNCH]}
    reserved = activity("reserved", "meal", parent_activity_id="saved-park", **fields)
    available = {**reserved, "activity_id": "available"}
    meals = [activity(ident, "meal", parent_activity_id="new-park", **fields)
             for ident in ("first", "second", "reserved")]
    details = {row["activity_id"]: {} for row in [park, *meals]}
    assert identity.previous_activity_ids([park, *meals], details, [old_park, reserved, available],
                                          {"activity_details": {}}, set()) == {
        "new-park": "saved-park", "first": "available", "reserved": "reserved",
    }


def test_previous_outside_meal_checks_date_needs_vendor_rule_and_window():
    row = activity("new", "meal", item_id=None, satisfies_meals=[LUNCH],
                   earliest_start=720, latest_end=780, last_entry=730, dining={"dish_id": "cake"})
    old = activity("old", "meal", item_id=None, satisfies_meals=[LUNCH],
                   start=730, end=780, dining={"dish_id": "cake"})
    detail = {"vendor_id": "vendor1", "opening_rule_id": "rule1"}
    details = {"old": detail}
    mismatches = [{"date": str(SECOND)}, {"parent_activity_id": PARK}, {"satisfies_meals": []},
                  {"start": 719}, {"start": 731}, {"end": 781}, {"dining": {"dish_id": "other"}}]
    for changes in mismatches:
        assert match(row, [{**old, **changes}], detail=detail, details=details) is None
    for key in ("vendor_id", "opening_rule_id"):
        assert match(row, [old], detail=detail, details={"old": {**detail, key: "other"}}) is None
    assert match(row, [old], detail=detail, details=details, used={"old"}) is None
    assert match(row, [{**old, "date": str(SECOND)}, old], detail=detail, details=details) is old


def test_previous_outside_meal_supports_older_dish_details():
    row = activity("new", "meal", item_id=None, satisfies_meals=[LUNCH],
                   earliest_start=720, latest_end=780, last_entry=None, dining={"dish_id": "cake"})
    old = activity("old", "meal", item_id=None, satisfies_meals=[LUNCH], start=730, end=780)
    detail = {"vendor_id": "vendor1", "opening_rule_id": "rule1", "food_id": "cake"}
    details = {"old": detail}
    assert match(row, [old], detail=detail, details=details, previous_dishes={"old": "other"}) is None
    assert match(row, [old], detail=detail, details=details, previous_dishes={"old": "cake"}) is old
    assert match(row, [old], detail=detail, details=details) is old
    assert match(row, [old], detail=detail, details={"old": {**detail, "food_id": "other"}}) is None


def test_historical_id_advances_past_existing_revisions():
    historical = activity(f"{PARK}#r1")
    original = [historical, activity(f"{PARK}#r3", day=SECOND), activity("unrelated#r9")]
    assert identity.revised_id(PARK, []) == f"{PARK}#r1"
    assert identity.previous_activity_ids([activity("new")], {"new": {}}, original,
                                          {"activity_details": {}}, {historical["activity_id"]}) == {"new": f"{PARK}#r4"}


def test_replan_distinguishes_two_dated_candidates_inheriting_one_visit_id():
    first_id = "visit:place:park:regular:2026-11-28"
    second_id = "visit:place:park:regular:2026-11-29"
    original = activity(first_id, "park_visit", item_id="place:park")
    second = {**original, "date": str(SECOND), "activity_id": second_id}
    snapshot = {"activities": [dict(original), second], "activity_details": {first_id: {"day": 1}, second_id: {"day": 2}},
                "rests": [], "commitments": []}
    context = {"base": {"days": [{"date": str(FIRST), "activities": [original]}]},
               "base_preparation": {"activity_details": {first_id: {}}},
               "scope": {"dates": [str(FIRST), str(SECOND)]}, "states": {}}

    protect_and_rename(snapshot, context)

    first_option = "visit:place:park:regular:2026-11-28@2026-11-28"
    second_option = "visit:place:park:regular:2026-11-28@2026-11-29"
    assert [row["activity_id"] for row in snapshot["activities"]] == [first_option, second_option]
    assert snapshot["stable_ids"] == {first_option: first_id, second_option: first_id}
    assert [snapshot["activity_details"][option]["day"] for option in (first_option, second_option)] == [1, 2]
