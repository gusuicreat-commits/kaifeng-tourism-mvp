from datetime import date

import pytest
from ortools.sat.python import cp_model

from bianliang.content import models as content
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import Model
from bianliang.planning.costs import candidate_costs
from bianliang.planning.facts import load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.transfers import FixtureTransferProvider
from tests.planning_helpers import at, document, entries
from tests.s3_helpers import BUDGET
from tests.test_multiday_costs import price, ticket
from tests.test_planner import activity, problem
from tests.test_planning_prepare import run

DAY = date(2026, 11, 28)


@pytest.fixture
def evening_park(db_session, planning_catalog):
    for place_id in ("park", "restaurant1", "restaurant2"):
        planning_catalog.opening(place_id, "09:00", "22:00", day=DAY)
    planning_catalog.show_session("show1", "19:40", "20:50", day=DAY)
    db_session.get(content.Place, "park").suggested_stay_min = 240
    planning_catalog.add(content.PlaceFacility, facility_id="food-b", place_id="park", name="孙羊正店", category="food")
    planning_catalog.add(content.PlaceFacility, facility_id="food-a", place_id="park", name="东京食坊", description="food；餐饮")
    planning_catalog.add(content.PlaceFacility, facility_id="hotel", place_id="park", name="满庭芳", description="hotel；住宿")
    closed = planning_catalog.add(content.PlaceFacility, facility_id="closed", place_id="park", name="Closed", category="food")
    closed.business_status = "closed"
    doc = document(dates={"start_date": str(DAY), "end_date": str(DAY)},
                   day_windows={"default": {"start": "09:00", "end": "22:00"}, "overrides": {}},
                   visit_durations={}, meal_authorizations={"state": "unset", "value": None})
    selected = entries(db_session, [("place:park", "must"), ("program:show1", "must")])
    return load_facts(db_session), doc, selected


def preparation(evening_park, *, selected=None, doc=None):
    facts, original_doc, original_selected = evening_park
    return prepare("f17", selected if selected is not None else original_selected,
                   doc if doc is not None else original_doc, ["play"], DAY, facts,
                   FixtureTransferProvider(default_minutes=5))


def nested_meals(activities):
    return [row for row in activities if row["kind"] == "meal" and row["parent_activity_id"]]


def test_overlapping_park_meals_credit_only_one_stop(evening_park):
    facts, doc, selected = evening_park
    facts['vendor'] = {}
    doc['meal_authorizations'] = {'state': 'value', 'value': {'meals': [
        {'date': str(DAY), 'meal': name, 'window': {'start': '13:00', 'end': '14:00'}, 'stay_min': 60}
        for name in ('lunch', 'dinner')]}}
    snapshot = preparation(evening_park, selected=selected[:1])
    result, checked = run(snapshot)
    assert checked['confirmable']
    assert len(nested_meals(snapshot['activities'])) == 2
    meal, = nested_meals(candidate_days(snapshot, result.schedule)[0]['activities'])
    assert meal['satisfies_meals'] == [meal['meal_need_id']]
    coverage = meal_coverage(snapshot, result.schedule)
    assert [row['need_id'] for row in coverage if row['satisfied']] == meal['satisfies_meals']
    assert [row['reason'] for row in coverage if not row['satisfied']] == ['meal_overlap']


@pytest.mark.parametrize(("last_entry", "park_size", "reference", "idle"), [
    (1100, 150, 240, 0), (900, 350, 240, 40), (900, 350, None, 260),
])
def test_reference_tour_counts_towards_occupied_time(last_entry, park_size, reference, idle):
    park = activity("park", 45, kind="park_visit", latest_end=1320, last_entry=last_entry,
                    park_base_min=45 if reference is not None else None, park_empty_min=reference)
    show = activity("show", 70, kind="session", parent_activity_id="park", latest_end=1320,
                    fixed_start=1180, fixed_end=1250)
    request = problem([park, show])
    request.day.window_end = 1320
    model = Model(request)
    model.activities()
    solver = cp_model.CpSolver()
    assert solver.solve(model.cp) == cp_model.OPTIMAL
    assert solver.value(model.intervals["park"].size) == park_size
    assert solver.value(sum(model.idle_minutes)) == idle


def test_reference_tour_adds_to_in_park_meals_show_and_transitions():
    park = activity("park", 45, kind="park_visit", latest_end=1320, park_base_min=45, park_empty_min=240)
    show = activity("show", 70, kind="session", parent_activity_id="park", latest_end=1320,
                    fixed_start=1180, fixed_end=1250)
    meal_starts = {"lunch": 720, "dinner": 1080}
    meals = [activity(name, 60, kind="meal", origin="system", item_id=None, satisfies_items=[],
                      satisfies_meals=[name], parent_activity_id="park", latest_end=1320,
                      fixed_start=start, fixed_end=start + 60, optional=False)
             for name, start in meal_starts.items()]
    needs = [{"need_id": name, "date": "2026-11-17", "meal": name,
              "window_start": start, "window_end": start + 60, "stay_min": 60}
             for name, start in meal_starts.items()]
    request = problem([park, *meals, show], meal_needs=needs)
    request.day.window_end = 1320
    model = Model(request)
    model.activities()
    model.cp.add(model.intervals["park"].start == 570)
    model.cp.add(model.intervals["park"].end == 1250)
    solver = cp_model.CpSolver()
    assert solver.solve(model.cp) == cp_model.OPTIMAL
    assert solver.value(model.intervals["park"].size) == 680
    assert solver.value(sum(model.idle_minutes)) == 220


def test_evening_show_allows_dinner_in_the_park(evening_park):
    snapshot = preparation(evening_park)
    options = nested_meals(snapshot["activities"])
    assert {row["title"] for row in (snapshot["activity_details"][option["activity_id"]] for option in options)} == {"午饭", "晚饭"}
    result, checked = run(snapshot)
    assert checked["confirmable"], checked
    day = candidate_days(snapshot, result.schedule)[0]
    park = next(row for row in day["activities"] if row["kind"] == "park_visit")
    show = next(row for row in day["activities"] if row["kind"] == "session")
    meals = {row["satisfies_meals"][0].split(":")[-1]: row for row in day["activities"] if row["kind"] == "meal"}
    lunch, dinner = meals["lunch"], meals["dinner"]
    assert dinner["activity_id"] == f"system:meal:{DAY}:dinner:in_park:{park['activity_id']}"
    assert park["start"] <= 16 * 60 + 50 and max(0, park["start"] - lunch["end"]) <= 30
    assert park["start"] <= dinner["start"] and dinner["end"] + POLICY.in_park_transition_min <= show["start"]
    assert dinner["dining"] is dinner["meal_pick"] is None
    assert dinner["cost"]["known"] is False and dinner["cost"]["reason"] == "in_park_dining_price_missing"
    assert dinner["meal_note"] == "园内就餐：东京食坊、孙羊正店（园内餐饮营业时间未收录，以现场为准）"
    assert {ref.get("object_id") or ref["source_id"] for ref in dinner["evidence"]} == {"food-a", "food-b", "planning-fixture"}
    assert next(row for row in meal_coverage(snapshot, result.schedule) if row["meal"] == "dinner")["satisfied"]

    invalid = [row.model_copy(update={"start": park["end"], "end": park["end"] + 60})
               if row.activity_id == dinner["activity_id"] else row for row in result.schedule]
    assert any(issue["code"] == "meal_outside_park" for issue in review(snapshot, invalid)["issues"])


def test_evening_show_without_facilities_keeps_dinner_outside(evening_park):
    facts, _, _ = evening_park
    facts.pop("facility")
    snapshot = preparation(evening_park)
    result, checked = run(snapshot)
    assert checked["confirmable"]
    rows = candidate_days(snapshot, result.schedule)[0]["activities"]
    dinner = next(row for row in rows if row["kind"] == "meal" and row["satisfies_meals"] == [f"meal:{DAY}:dinner"])
    park = next(row for row in rows if row["kind"] == "park_visit")
    assert dinner["meal_pick"] and dinner["end"] + 5 <= park["start"]


def test_nearby_ranked_vendor_beats_in_park_lunch(evening_park):
    _, doc, selected = evening_park
    doc["meal_authorizations"] = {"state": "value", "value": {"meals": [{
        "date": str(DAY), "meal": "lunch", "window": {"start": "11:00", "end": "14:30"}, "stay_min": 60,
    }]}}
    snapshot = preparation(evening_park, selected=selected[:1])
    assert len(nested_meals(snapshot["activities"])) == 1
    result, checked = run(snapshot)
    assert checked["confirmable"], checked
    lunch, = [row for row in candidate_days(snapshot, result.schedule)[0]["activities"] if row["kind"] == "meal"]
    assert lunch["meal_pick"] and lunch["parent_activity_id"] is None


@pytest.mark.parametrize("hard_budget", [False, True])
def test_in_park_meal_cost_is_separate_from_park_ticket(db_session, planning_catalog, evening_park, hard_budget):
    _, doc, selected = evening_park
    ticket(planning_catalog, "park-show-pass", [("place", "park"), ("program", "show1")], 12000)
    price(planning_catalog, "park-direct", "place", "park", 15000)
    if hard_budget:
        doc["budget"] = {"state": "value", "strength": "hard", "value": {**BUDGET,
                         "amount_minor": 24000, "categories": ["tickets", "food"]}}
    snapshot = preparation((load_facts(db_session), doc, selected))
    cost_rules = snapshot["planner_input"]["cost_rules"]
    dinner, = [row for row in nested_meals(snapshot["activities"]) if row["satisfies_meals"] == [f"meal:{DAY}:dinner"]]
    options = cost_rules["activity_options"]
    assert options[dinner["activity_id"]] == [{"ticket": None, "known_minor": 0, "covers": [], "price_known": False}]
    parent_options = options[dinner["parent_activity_id"]]
    covered, = [option["covers"] for option in parent_options if option["ticket"] == "park-show-pass"]
    show, = [row for row in snapshot["activities"] if row["kind"] == "session"]
    assert covered == [show["activity_id"]]

    result, checked = run(snapshot)
    days = candidate_days(snapshot, result.schedule)
    costs = candidate_costs(snapshot, days)
    item, = [row for row in costs["items"] if row.get("activity_id") == dinner["activity_id"]]
    assert (item["category"], item["known"], item["amount_minor"], item["reason"], item["quantity"]) == (
        "food", False, None, "in_park_dining_price_missing", 2,
    )
    assert not any(key in item for key in ("covered_by", "ticket_product_id", "price_rule_ids"))
    assert costs["by_category"]["food"]["unknown_count"] == sum(
        row["kind"] == "meal" for row in days[0]["activities"]
    )
    ticket_rows = [row for row in costs["items"] if row["category"] == "tickets"]
    assert sorted(row["amount_minor"] for row in ticket_rows) == [0, 24000]
    if hard_budget:
        assert cost_rules["remaining_minor"] == 24000
        assert "budget_exceeded" not in {issue["code"] for issue in checked["issues"]}
        assert any(issue["code"] == "budget_incomplete" for issue in checked["issues"])


@pytest.mark.parametrize(("field", "value"), [("dietary_exclusions", [{"text": "no peanuts"}]),
                                               ("spiciness", {"max": "none"})])
def test_hard_diet_blocks_unverified_park_meals(evening_park, field, value):
    _, doc, _ = evening_park
    doc[field] = {"state": "value", "value": value, "strength": "hard"}
    assert not nested_meals(preparation(evening_park)["activities"])


def test_meal_window_is_clipped_by_park_opening(evening_park):
    facts, _, selected = evening_park
    rule = facts["opening_rule"][f"open:park:{DAY}"]
    rule.update(opens_at=at("11:15", DAY).isoformat(), closes_at=at("17:45", DAY).isoformat())
    snapshot = preparation(evening_park, selected=selected[:1])
    meal, = nested_meals(snapshot["activities"])
    assert (meal["earliest_start"], meal["latest_end"], meal["duration_min"]) == (675, 750, 60)
    assert meal["satisfies_meals"] == [f"meal:{DAY}:lunch"]


@pytest.mark.parametrize("fixed_minutes,minutes,explanation", [
    (None, 240, "园区停留共 240 分钟：自由游览 180 分钟（含入园） + 用餐 60 分钟。"),
    (60, 60, "园区停留共 60 分钟：用餐 60 分钟。"),
])
def test_meal_alone_preserves_the_reference_park_duration(evening_park, fixed_minutes, minutes, explanation):
    _, doc, selected = evening_park
    if fixed_minutes:
        doc["visit_durations"]["value"] = {"place:park": {"minutes": fixed_minutes}}
    snapshot = preparation(evening_park, selected=selected[:1], doc=doc)
    meal = next(row for row in nested_meals(snapshot["activities"]) if row["satisfies_meals"] == [f"meal:{DAY}:lunch"])
    meal["optional"] = False
    snapshot["planner_input"]["activities"] = snapshot["activities"]
    result, checked = run(snapshot)
    assert checked["confirmable"]
    park = next(row for row in candidate_days(snapshot, result.schedule)[0]["activities"] if row["kind"] == "park_visit")
    assert park["end"] - park["start"] == minutes
    assert park.get("suggest_park_projects", False) == (fixed_minutes is None)
    assert park["visit_duration"]["explanation"] == explanation


def test_in_park_replan_matches_meal_need_and_stable_parent(evening_park):
    facts, doc, selected = evening_park
    original = preparation(evening_park)
    result, _ = run(original)
    day = candidate_days(original, result.schedule)[0]
    dinner = next(row for row in nested_meals(day["activities"]) if row["satisfies_meals"] == [f"meal:{DAY}:dinner"])
    original_dinner_id = dinner["activity_id"]
    park = next(row for row in day["activities"] if row["kind"] == "park_visit")
    for row in day["activities"]:
        if row["parent_activity_id"] == park["activity_id"]:
            row["parent_activity_id"] = "previous-park"
    park["activity_id"] = "previous-park"
    dinner["activity_id"] = "previous-park-dinner"
    context = {"base": {"day": day, "costs": {"items": []}}, "base_preparation": original, "base_document": doc,
               "scope": {"dates": [str(DAY)], "anchor": {"place_id": "park", "time": "15:00", "label": "Park",
                                                           "coordinate_system": "unknown"}}, "states": {}}
    snapshot = prepare("f17-replan", selected, doc, ["play"], DAY, facts,
                       FixtureTransferProvider(default_minutes=5), replan=context)
    result, checked = run(snapshot)
    assert checked["confirmable"]
    refreshed = candidate_days(snapshot, result.schedule)[0]["activities"]
    meal = next(row for row in refreshed if row["activity_id"] == "previous-park-dinner")
    assert meal["parent_activity_id"] == "previous-park"
    assert meal["cost"]["reason"] == "in_park_dining_price_missing"
    assert not any(row["activity_id"] == original_dinner_id for row in snapshot["activities"])
