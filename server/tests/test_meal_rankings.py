from datetime import timedelta

import pytest

from bianliang.content import models as content
from bianliang.planner.solver import solve
from bianliang.planning.costs import candidate_costs
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.free_time import suggestions
from bianliang.planning.meal_rankings import BREAKFAST, SIGNATURE, SPICY, dish_identity, likes_spicy, ranked_dishes
from bianliang.planning.meals import effective_meals
from bianliang.planning.presentation import candidate_days
from bianliang.planning.replan import daily_document, occupied_dining, preserved_meals, protect_and_rename
from tests.planning_helpers import DAY, document, lunch, prepared
from tests.test_free_time import mark_location, route_day
from tests.test_multiday import overnight, solved, trip_document, trip_prepared
from tests.test_planner import activity, problem


@pytest.mark.parametrize("start,end,expected", [
    ("09:00", "18:00", [("lunch", 660, 810, 60), ("dinner", 1020, 1080, 60)]),
    ("09:00", "17:59", [("lunch", 660, 810, 60)]),
    ("08:00", "21:00", [("breakfast", 480, 510, 30), ("lunch", 660, 810, 60), ("dinner", 1020, 1140, 60)]),
])
def test_default_meals_fit_each_day(start, end, expected):
    doc = document(meal_authorizations={"state": "unset"}, day_windows={"default": {"start": "07:00", "end": "21:00"},
                   "overrides": {str(DAY): {"start": start, "end": end}}})
    assert [(row["meal"], row["start"], row["end"], row["stay_min"]) for row in effective_meals(doc, DAY)] == expected
    assert len(effective_meals(doc, DAY + timedelta(days=1))) == 3


def test_unlimited_disables_meals_and_explicit_meals_inherit_each_missing_parameter():
    assert effective_meals(document(), DAY) == []
    doc = document(meal_authorizations={"meals": [
        {"date": str(DAY), "meal": "lunch", "stay_min": 45},
        {"date": str(DAY), "meal": "dinner", "window": {"start": "16:00", "end": "18:00"}},
    ]})
    assert [(row["meal"], row["start"], row["end"], row["stay_min"]) for row in effective_meals(doc, DAY)] == [
        ("lunch", 660, 810, 45), ("dinner", 960, 1080, 60),
    ]


@pytest.mark.parametrize("food_id,covers", [("food_wb_000001", True), ("almond-tea", False)])
def test_only_ranked_basket_food_automatically_satisfies_lunch(db_session, planning_catalog, food_id, covers):
    if not covers:
        planning_catalog.food(food_id, ["vendor1"]).name = "杏仁茶"
    snapshot = prepared(db_session, [(f"food:{food_id}", "must")], document(meal_authorizations=lunch(stay=60)))
    result = solved(snapshot)
    day, = candidate_days(snapshot, result.schedule)
    meal, = [row for row in day["activities"] if row["satisfies_meals"]]
    assert meal["origin"] == ("basket" if covers else "system")
    assert (meal.get("meal_pick") is None) == covers


@pytest.mark.parametrize("preference,expected", [("爱吃辣", True), ("麻辣", True), ("香辣", True),
                                                 ("不吃辣", False), ("少辣", False), ("微辣", False)])
def test_spicy_taste_requires_positive_preference(preference, expected):
    assert likes_spicy([preference]) == expected


def test_spicy_lunch_uses_consecutive_ranks_and_missing_entries_are_reported(db_session, planning_catalog):
    assert [name for name, _ in ranked_dishes("breakfast", True)][:3] == [SPICY, SPICY, BREAKFAST]
    planning_catalog.vendor("ven_wb_000022", "restaurant2", spicy="hot")
    for hard_limit in (False, True):
        spice = {"state": "value", "strength": "hard", "value": {"max": "none"}} if hard_limit else {"state": "unset"}
        snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch(),
                            taste_preferences=["爱吃辣"], spiciness=spice))
        ranked = {row["dining"]["vendor_id"]: row["meal_pick"] for row in snapshot["activities"] if row.get("meal_pick")}
        assert ranked["vendor1"] == {"list": SIGNATURE, "rank": 3, "dish": "灌汤包"}
        assert ("ven_wb_000022" in ranked) == (not hard_limit)
        if not hard_limit:
            assert ranked["ven_wb_000022"] == {"list": SPICY, "rank": 2, "dish": "芥辣肉丝带底"}
        assert any(row["code"] == "meal_ranking_entry_unavailable" and row["dish"] == "桶子鸡"
                   for row in snapshot["assumptions"])


def test_dish_identity_matches_ranked_aliases_and_named_dishes_without_ids():
    assert dish_identity("food_wb_000001", "灌汤小笼包") == dish_identity(None, "灌汤包")
    assert dish_identity("local-dish", "芥辣肉丝带底") == dish_identity(None, "芥辣肉丝带底")


def test_candidate_pruning_unites_top_five_and_nearest_three(db_session, planning_catalog):
    mark_location(db_session.get(content.Place, "start"))
    mark_location(db_session.get(content.Place, "restaurant1"), 0.2)
    mark_location(db_session.get(content.Place, "restaurant2"))
    far, near = [], []
    for index in range(8):
        identity = f"store-{index}"
        mark_location(planning_catalog.place(identity, "restaurant", catalog=False), 0.2 if index < 5 else 0.002)
        planning_catalog.opening(identity)
        planning_catalog.vendor(identity, identity)
        (far if index < 5 else near).append(identity)
    for identity in far:
        planning_catalog.add(content.FoodSupply, supply_id=f"supply-{identity}", vendor_id=identity, food_id="food_wb_000001")
    planning_catalog.food("food_wb_000003", near)
    for food_id, vendor_id in zip(("food_wb_000020", "food_wb_000010", "food_wb_000008"), far[1:]):
        planning_catalog.food(food_id, [vendor_id])
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    options = [row for row in snapshot["activities"] if row.get("meal_pick")]
    assert {(row["meal_pick"]["rank"], row["dining"]["vendor_id"]) for row in options} == {
        (1, far[0]), (1, far[1]), (2, "vendor2"), (3, near[0]), (3, near[1]), (4, far[1]), (5, far[2]),
    }
    assumption = next(row for row in snapshot["assumptions"] if row["code"] == "meal_candidates_pruned")
    assert (assumption["kept"], assumption["available"], assumption["ranked_limit"]) == (7, 13, 5)
    assert (assumption["vendors"], assumption["available_vendors"], assumption["ranked_vendors_per_dish"]) == (6, 10, 2)


@pytest.fixture
def extra_lunch_vendors(db_session, planning_catalog):
    second_day = DAY + timedelta(days=1)
    mark_location(db_session.get(content.Place, "start"))
    for restaurant, distance in (("restaurant1", 0.001), ("restaurant2", 0.020)):
        mark_location(db_session.get(content.Place, restaurant), distance)
        planning_catalog.opening(restaurant, day=second_day)
    for index in range(2, 7):
        vendor_id = f"dumpling-{index}"
        mark_location(planning_catalog.place(vendor_id, "restaurant", catalog=False), index * 0.001)
        planning_catalog.opening(vendor_id)
        planning_catalog.opening(vendor_id, day=second_day)
        planning_catalog.vendor(vendor_id, vendor_id)
        planning_catalog.add(content.FoodSupply, supply_id=f"supply-{vendor_id}", vendor_id=vendor_id, food_id="food_wb_000001")
    mark_location(planning_catalog.place("fish-2", "restaurant", catalog=False), 0.030)
    planning_catalog.opening("fish-2")
    planning_catalog.opening("fish-2", day=second_day)
    planning_catalog.vendor("fish-2", "fish-2")
    planning_catalog.add(content.FoodSupply, supply_id="supply-fish-2", vendor_id="fish-2", food_id="food_wb_000002")
    planning_catalog.food("food_wb_000003", ["vendor1"])


def test_lunch_candidates_keep_three_dishes_and_distinguish_dishes_at_the_same_vendor(db_session, planning_catalog,
                                                                                       extra_lunch_vendors):
    planning_catalog.add(content.FoodSupply, supply_id="vendor1-fish", vendor_id="vendor1", food_id="food_wb_000002")
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    options = [row for row in snapshot["activities"] if row.get("meal_pick")]
    assert {(row["dining"]["vendor_id"], row["meal_pick"]["dish"], row["meal_pick"]["rank"]) for row in options} == {
        ("vendor1", "灌汤包", 1), ("vendor1", "鲤鱼焙面", 2), ("vendor1", "桶子鸡", 3),
        ("vendor2", "鲤鱼焙面", 2), ("dumpling-2", "灌汤包", 1), ("dumpling-3", "灌汤包", 1),
        ("dumpling-4", "灌汤包", 1), ("dumpling-5", "灌汤包", 1),
    }
    assert len(options) == len({row["activity_id"] for row in options}) == 8
    for row in options:
        detail = snapshot["activity_details"][row["activity_id"]]
        assert detail["food_id"] == row["dining"]["dish_id"]
    assumption = next(row for row in snapshot["assumptions"] if row["code"] == "meal_candidates_pruned")
    assert (assumption["kept"], assumption["available"], assumption["vendors"]) == (8, 10, 6)


@pytest.mark.parametrize("source", ["basket", "occupied"])
def test_ranked_quota_skips_first_dish_in_basket_or_occupied(db_session, planning_catalog, source):
    for food_id in ("food_wb_000003", "food_wb_000020", "food_wb_000010", "food_wb_000008"):
        planning_catalog.food(food_id, ["vendor2"])
    second_day = DAY + timedelta(days=1)
    selections = [("place:park", "must")]
    replan = None
    if source == "basket":
        selections.append(("food:food_wb_000001", "want"))
        snapshot = prepared(db_session, selections, document(meal_authorizations=lunch()))
    else:
        base = prepared(db_session, selections, document(meal_authorizations=lunch()))
        days = candidate_days(base, solved(base).schedule)
        for place_id in ("park", "restaurant1", "restaurant2"):
            planning_catalog.opening(place_id, day=second_day)
        authorization = lunch()
        authorization["meals"][0]["date"] = str(second_day)
        replan = {"base": {"days": days, "costs": candidate_costs(base, days)}, "base_preparation": base,
                  "scope": {"dates": [str(second_day)], "input_changes": True}, "states": {}}
        snapshot = trip_prepared(db_session, selections, trip_document(meal_authorizations=authorization),
                                 nights=[overnight()], replan=replan)
    assert {row["meal_pick"]["rank"] for row in snapshot["activities"] if row.get("meal_pick")} == set(range(1, 7))


def test_two_lunches_vary_with_many_top_dish_vendors(db_session, extra_lunch_vendors):
    second_day = DAY + timedelta(days=1)
    authorization = lunch()
    authorization["meals"].append({**authorization["meals"][0], "date": str(second_day)})
    args = (db_session, [("place:park", "must")], trip_document(meal_authorizations=authorization))
    snapshot = trip_prepared(*args, nights=[overnight()])
    days = candidate_days(snapshot, solved(snapshot).schedule)
    first_lunch, second_lunch = [next(row for row in day["activities"] if row["kind"] == "meal") for day in days]
    assert {first_lunch["meal_pick"]["dish"], second_lunch["meal_pick"]["dish"]} == {"灌汤包", "鲤鱼焙面"}
    assert second_lunch["dining"]["vendor_id"] != first_lunch["dining"]["vendor_id"]


def test_second_day_lunch_avoids_dish_eaten_on_first_day(db_session, extra_lunch_vendors):
    second_day = DAY + timedelta(days=1)
    selections = [("place:park", "must")]
    snapshot = prepared(db_session, selections, document(meal_authorizations=lunch()))
    days = candidate_days(snapshot, solved(snapshot).schedule)
    first_lunch = next(row for row in days[0]["activities"] if row["kind"] == "meal")
    assert first_lunch["meal_pick"]["dish"] == "灌汤包"

    authorization = lunch()
    authorization["meals"][0]["date"] = str(second_day)
    replan = {"base": {"days": days, "costs": candidate_costs(snapshot, days)}, "base_preparation": snapshot,
              "scope": {"dates": [str(second_day)], "input_changes": True},
              "states": {first_lunch["activity_id"]: {"state": "completed"}}}
    refreshed = trip_prepared(db_session, selections, trip_document(meal_authorizations=authorization),
                              nights=[overnight()], replan=replan)
    assert refreshed["planner_input"]["occupied_dining"] == [{**first_lunch["dining"], "date": str(DAY)}]
    assert any(row.get("meal_pick", {}).get("dish") == "灌汤包"
               for row in refreshed["activities"] if row["kind"] == "meal")
    refreshed_days = candidate_days(refreshed, solved(refreshed).schedule)
    refreshed_lunch = next(row for day in refreshed_days if day["date"] == str(second_day)
                           for row in day["activities"] if row["kind"] == "meal")
    assert refreshed_lunch["meal_pick"]["dish"] != "灌汤包"
    assert refreshed_lunch["dining"]["vendor_id"] != first_lunch["dining"]["vendor_id"]


def ranked_lunch(identity, rank):
    return activity(identity, 60, kind="meal", origin="system", item_id=None, satisfies_items=[],
                    satisfies_meals=["lunch"], earliest_start=660, latest_end=720, loc_id=identity,
                    meal_pick={"list": SIGNATURE, "rank": rank, "dish": identity},
                    dining={"vendor_id": identity, "dish_id": identity})


def transfer(source, target, minutes, cost=0):
    return {"from_loc": source, "to_loc": target, "minutes": minutes, "mode": "walk",
            "source_ref": {"kind": "fixture"}, "known_cost_minor": cost}


def lunch_problem(activities, transfers, **kwargs):
    return problem(activities, transfers=transfers, meal_needs=[{
        "need_id": "lunch", "date": str(DAY), "meal": "lunch", "window_start": 660, "window_end": 720, "stay_min": 60,
    }], **kwargs)


@pytest.mark.parametrize("detour,expected", [(14, "first"), (15, "second"), (16, "second")])
def test_rank_is_worth_fifteen_travel_minutes_then_price_breaks_tie(detour, expected):
    activities = [activity("park", 120, fixed_start=540, fixed_end=660), ranked_lunch("first", 1), ranked_lunch("second", 2)]
    transfers = [transfer("here", "first", 0), transfer("here", "second", 0),
                 transfer("first", "here", detour, 100), transfer("second", "here", 0)]
    result = solve(lunch_problem(activities, transfers))
    assert {row.activity_id for row in result.schedule} == {"park", expected}


def test_wanted_place_takes_priority_over_ranked_lunch():
    activities = [activity("park", 120, fixed_start=540, fixed_end=660),
                  activity("wanted", 30, loc_id="second", fixed_start=725, fixed_end=755),
                  ranked_lunch("first", 1), ranked_lunch("second", 2)]
    transfers = [transfer("here", "first", 0), transfer("here", "second", 0),
                 transfer("first", "here", 0), transfer("second", "here", 0), transfer("first", "second", 10)]
    result = solve(lunch_problem(activities, transfers, priorities={"wanted": "want"}))
    assert {row.activity_id for row in result.schedule} == {"park", "wanted", "second"}


def test_ranked_lunch_avoids_basket_dish_and_vendor_independently():
    basket = activity("basket", 60, fixed_start=540, fixed_end=600,
                      dining={"dish_id": "first", "vendor_id": "second"})
    activities = [basket, ranked_lunch("first", 1), ranked_lunch("second", 2), ranked_lunch("third", 3)]
    transfers = [transfer(source, target, 0) for identity in ("first", "second", "third")
                 for source, target in (("here", identity), (identity, "here"))]
    result = solve(lunch_problem(activities, transfers))
    assert {row.activity_id for row in result.schedule} == {"basket", "third"}


def shown_dining(request, schedule, vendor_title=None):
    planner_input = request.model_dump(mode="json")
    activities = planner_input["activities"]
    snapshot = {"date": planner_input["day"]["date"], "planner_input": planner_input, "activities": activities,
                "activity_details": {row["activity_id"]: {"title": row["activity_id"], "selected_vendor":
                                     {"title": vendor_title} if vendor_title else None} for row in activities},
                "transfers": planner_input["transfers"], "locations": {}}
    return [row for day in candidate_days(snapshot, schedule) for row in day["activities"] if row.get("dining")]


def shown_meals(request, schedule):
    return [row for row in shown_dining(request, schedule) if row["meal_pick"]]


def basket_dish(identity, item, vendor, slot, start, **options):
    return activity(identity, 60, kind="food", item_id=item, satisfies_items=[item], satisfies_meals=[slot],
                    earliest_start=start, latest_end=start + 60, dining={"vendor_id": vendor, "dish_id": item}, **options)


def lunch_and_dinner(activities):
    return problem(activities, meal_needs=[
        {"need_id": slot, "meal": slot, "date": str(DAY), "window_start": start, "window_end": start + 60, "stay_min": 60}
        for slot, start in [("lunch", 660), ("dinner", 960)]])


@pytest.mark.parametrize("alternative", [True, False])
def test_basket_meals_prefer_two_stores_and_explain_both_unavoidable_repeats(alternative):
    lunch = basket_dish("first", "dumplings", "A", "lunch", 660)
    dinner = basket_dish("second", "potstickers", "A", "dinner", 960)
    rows = [lunch, dinner]
    if alternative:
        rows.append({**dinner, "activity_id": "other-store", "dining": {**dinner["dining"], "vendor_id": "B"}})
    else:
        rows[0] = {**lunch, "kind": "visit", "item_id": "vendor:A", "satisfies_items": ["vendor:A"],
                   "dining": {"vendor_id": "A", "dish_id": None}}
    request = lunch_and_dinner(rows)
    result = solve(request)
    assert result.status == "feasible"
    meals = shown_dining(request, result.schedule)
    assert [row["satisfies_meals"] for row in meals] == [["lunch"], ["dinner"]]
    assert [row["dining"]["vendor_id"] for row in meals] == ["A", "B" if alternative else "A"]
    heavy, = [stage for stage in result.stage_report if stage.name == "heavy_meal_repeats"]
    assert (heavy.status, heavy.value) == ("optimal", 0 if alternative else 2)
    assert [row.get("meal_note") for row in meals] == ([None, None] if alternative else [
        "午饭和晚饭都在同一家店", "午饭和晚饭都在同一家店"])
    if not alternative:
        assert [row['meal_note'] for row in shown_dining(request, result.schedule, '甲店')] == ['午饭和晚饭都在甲店'] * 2


def test_system_supplement_precedes_a_repeated_basket_meal():
    first = basket_dish("first", "dumplings", "A", "lunch", 660)
    second = basket_dish("second", "potstickers", "A", "dinner", 960)
    snack = {**second, "activity_id": "snack", "earliest_start": 800, "latest_end": 860}
    supplement = {**ranked_lunch("third", 1), "loc_id": "here", "satisfies_meals": ["dinner"],
                  "earliest_start": 960, "latest_end": 1020, "dining": {"vendor_id": "C", "dish_id": "new"}}
    request = lunch_and_dinner([first, second, snack, supplement])
    result = solve(request)
    stages = [(stage.name, stage.value) for stage in result.stage_report]
    assert stages[stages.index(("heavy_meal_repeats", 0)):][:3] == [
        ("heavy_meal_repeats", 0), ("avoid_duplicate_meals", 1), ("light_meal_repeats", 0)]
    assert [(row["activity_id"], row["satisfies_meals"]) for row in shown_dining(request, result.schedule)] == [
        ("first", ["lunch"]), ("snack", []), ("third", ["dinner"])]


def test_noncovering_basket_snack_after_same_store_dinner():
    lunch = basket_dish("lunch", "dumplings", "B", "lunch", 660)
    dinner = {**ranked_lunch("meal", 1), "loc_id": "here", "satisfies_meals": ["dinner"],
              "earliest_start": 840, "latest_end": 900, "dining": {"vendor_id": "A", "dish_id": "new"}}
    snack = basket_dish("snack", "dessert", "A", "dinner", 960)
    request = lunch_and_dinner([lunch, dinner, snack])
    request.meal_needs[1].window_start, request.meal_needs[1].window_end = 840, 900
    result = solve(request)
    meals = shown_dining(request, result.schedule)
    assert [(row["activity_id"], row["satisfies_meals"]) for row in meals] == [
        ("lunch", ["lunch"]), ("meal", ["dinner"]), ("snack", [])]
    assert [(stage.name, stage.value) for stage in result.stage_report if stage.name.endswith("meal_repeats")] == [
        ("heavy_meal_repeats", 0), ("light_meal_repeats", 1)]
    assert [row.get("meal_note") for row in meals] == [None, "11月17日也安排了这家店", "不算正餐，算加餐"]


@pytest.mark.parametrize("second_start,heavy", [(720, 2), (840, 0)])
def test_overlapping_meal_windows_require_two_distinct_covering_activities(second_start, heavy):
    first = basket_dish("first", "dumplings", "A", "lunch", 660)
    second = basket_dish("second", "potstickers", "A", "lunch", second_start)
    request = lunch_and_dinner([{**first, "satisfies_meals": ["lunch", "dinner"]}, second])
    request.meal_needs[0].window_end = 780
    request.meal_needs[1].window_start, request.meal_needs[1].window_end = 660, 720
    result = solve(request)
    assert next(stage.value for stage in result.stage_report if stage.name == "heavy_meal_repeats") == heavy
    notes = [row.get("meal_note") for row in shown_dining(request, result.schedule)]
    assert notes == (["午饭和晚饭都在同一家店"] * 2 if heavy else [None, "不算正餐，算加餐"])


@pytest.mark.parametrize("same_store_dish,has_alternative,dinner_id,notes", [
    ("other-dish", True, "different-vendor", [None, "套餐行程里已有，换一家店尝尝"]),
    ("set", False, "same-vendor", [None, "午饭和晚饭都在同一家店"]),
])
def test_same_day_heavy_repeat_loses_to_same_dish_at_another_store(same_store_dish, has_alternative, dinner_id, notes):
    lunch_pick = {**ranked_lunch("lunch-pick", 1), "loc_id": "here", "dining": {"vendor_id": "first", "dish_id": "set"}}
    dinner = {**ranked_lunch("same-vendor", 1), "loc_id": "here", "satisfies_meals": ["dinner"],
              "earliest_start": 960, "latest_end": 1020, "dining": {"vendor_id": "first", "dish_id": same_store_dish}}
    alternative = {**dinner, "activity_id": "different-vendor", "dining": {"vendor_id": "second", "dish_id": "set"},
                   "meal_pick": {"list": SIGNATURE, "rank": 5, "dish": "套餐"}}
    park = activity("park", 60, fixed_start=540, fixed_end=600)
    request = problem([park, lunch_pick, dinner, *([alternative] if has_alternative else [])], meal_needs=[
        {"need_id": "lunch", "date": str(DAY), "meal": "lunch", "window_start": 660, "window_end": 720, "stay_min": 60},
        {"need_id": "dinner", "date": str(DAY), "meal": "dinner", "window_start": 960, "window_end": 1020, "stay_min": 60},
    ])
    result = solve(request)
    assert result.status == "feasible"
    meals = shown_meals(request, result.schedule)
    assert [meal["activity_id"] for meal in meals] == ["lunch-pick", dinner_id]
    assert [meal["meal_note"] for meal in meals] == notes


def test_same_store_with_basket_different_dish_is_light_not_heavy():
    basket = activity("basket", 60, fixed_start=540, fixed_end=600,
                      dining={"vendor_id": "same", "dish_id": "old"})
    duplicate = {**ranked_lunch("duplicate", 1), "loc_id": "here", "dining": basket["dining"]}
    new_dish = {**ranked_lunch("new-dish", 5), "loc_id": "here", "dining": {"vendor_id": "same", "dish_id": "new"}}
    result = solve(lunch_problem([basket, duplicate, new_dish], []))
    assert result.status == "feasible"
    assert {row.activity_id for row in result.schedule} == {"basket", "new-dish"}


@pytest.mark.parametrize("previous_vendor,previous_dish,selected,occupied,expected", [
    ("same", "new", False, False, None),
    ("same", "other", True, False, "11月17日也安排了这家店"),
    ("other", "new", True, False, "灌汤包行程里已有，换一家店尝尝"),
    ("same", "new", True, False, "11月17日已在这家店安排过灌汤包"),
    ("same", "new", False, True, "9月3日已在这家店安排过灌汤包"),
    ("same", "other", False, True, "9月3日也安排了这家店"),
])
def test_repeat_note_uses_only_scheduled_basket_and_occupied_dining(previous_vendor, previous_dish, selected, occupied, expected):
    dining = {"vendor_id": previous_vendor, "dish_id": previous_dish}
    basket = activity("basket", 60, dining=dining)
    lunch_pick = {**ranked_lunch("lunch-pick", 1), "loc_id": "here", "dining": {"vendor_id": "same", "dish_id": "new"},
                  "meal_pick": {"list": SIGNATURE, "rank": 1, "dish": "灌汤包"}}
    request = lunch_problem([basket, lunch_pick], [], occupied_dining=[{**dining, "date": "2026-09-03"}] if occupied else [])
    schedule = [{"activity_id": "lunch-pick", "start": 660, "end": 720}]
    if selected:
        schedule.append({"activity_id": "basket", "start": 900, "end": 960})
    meal, = shown_meals(request, schedule)
    assert meal["meal_note"] == expected


@pytest.mark.parametrize("only_one", [False, True])
def test_two_days_avoid_repeat_store_and_dish_until_candidates_run_out(db_session, planning_catalog, only_one):
    second_day = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second_day)
    if not only_one:
        planning_catalog.opening("restaurant2", day=second_day)
    else:
        db_session.get(content.Vendor, "vendor2").meal_periods = []
    authorization = lunch()
    authorization["meals"].append({**authorization["meals"][0], "date": str(second_day)})
    snapshot = trip_prepared(db_session, [("place:park", "must")], trip_document(meal_authorizations=authorization),
                             nights=[overnight()])
    result = solved(snapshot)
    days = candidate_days(snapshot, result.schedule)
    meals = [next(row for row in day["activities"] if row["kind"] == "meal") for day in days]
    distinct = 1 if only_one else 2
    assert len({row["dining"]["vendor_id"] for row in meals}) == distinct
    assert len({row["meal_pick"]["dish"] for row in meals}) == distinct
    assert not meals[0].get("meal_note")
    assert meals[1].get("meal_note") == ("11月17日午饭已在这家店安排过灌汤包" if only_one else None)


def test_basket_meal_at_a_vendor_from_the_previous_day():
    request = lunch_problem([basket_dish('first', 'cake', 'A', 'lunch', 660)], [],
                            occupied_dining=[{'vendor_id': 'A', 'dish_id': 'another', 'date': '2026-11-16'}])
    meal, = shown_dining(request, [{'activity_id': 'first', 'start': 660, 'end': 720}])
    assert meal['meal_note'] == '11月16日也安排了这家店'


def test_nearby_food_appears_once_at_best_store_and_excludes_scheduled_food_and_stores(db_session, planning_catalog):
    mark_location(db_session.get(content.Place, "restaurant1"), 0.001)
    mark_location(db_session.get(content.Place, "restaurant2"), 0.002)
    facts = Facts(load_facts(db_session))
    day = route_day([("park", 740, 760, None)], [("park", 5), (None, 5)])
    window = {"window_start": 660, "window_end": 1150}
    excluded = {"vendor:vendor1", "vendor:vendor2", "food:food_wb_000001", "food:food_wb_000002"}
    recommendations = suggestions(day, window, facts, document(), excluded)
    cake = [item for period in recommendations for item in period["items"] if item["item_id"] == "food:cake"]
    assert len(cake) == 1 and cake[0]["place_id"] == "restaurant1"
    blocked = suggestions(day, window, facts, document(), excluded, [{"vendor_id": "vendor1", "dish_id": "cake"}])
    assert blocked == []


def test_replan_keeps_completed_default_meal_and_drops_removed_pending_coverage():
    breakfast, lunch_id = f"meal:{DAY}:breakfast", f"meal:{DAY}:lunch"
    served = {"vendor_id": "vendor1", "dish_id": "dish"}
    previous = {"date": str(DAY), "start": {}, "end": {}, "activities": [
        {"activity_id": "served", "date": str(DAY), "satisfies_meals": [breakfast], "dining": served},
        {"activity_id": "pending", "date": str(DAY), "satisfies_meals": [lunch_id]},
    ]}
    coverage = [{"need_id": breakfast, "activity_ids": ["served"], "satisfied": True},
                {"need_id": lunch_id, "activity_ids": ["pending"], "satisfied": True}]
    next_day = DAY + timedelta(days=1)
    later_omission = {"need_id": f"meal:{next_day}:breakfast", "date": str(next_day), "activity_ids": [],
                      "satisfied": False, "reason": "meal_no_vendor"}
    context = {"base": {"days": [previous], "meals": [*coverage, later_omission]}, "scope": {"dates": [str(DAY)]},
               "states": {"served": {"state": "completed"}}, "base_preparation": {"activity_details": {}}}
    doc = document(meal_authorizations={"state": "unset"}, day_windows={"default": {"start": "07:00", "end": "21:00"}})
    assert [row["meal"] for row in effective_meals(daily_document(doc, context, DAY), DAY)] == ["lunch", "dinner"]
    assert occupied_dining(context) == [{**served, "date": str(DAY)}]
    assert list(preserved_meals(context, [])) == [coverage[0], later_omission]


def test_replan_keeps_one_stable_meal_id_with_overlapping_opening_rules(db_session, planning_catalog):
    args = (db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    snapshot = prepared(*args)
    result = solved(snapshot)
    day, = candidate_days(snapshot, result.schedule)
    meal = next(row for row in day["activities"] if row["kind"] == "meal")
    planning_catalog.opening(meal["selected_vendor"]["place_id"], identity="another-opening")
    current = prepared(*args)
    current["commitments"] = []
    context = {"base": {"days": [day]}, "base_preparation": snapshot, "scope": {"dates": [str(DAY)]}, "states": {}}
    protect_and_rename(current, context)
    same_vendor = [row for row in current["activities"] if row.get("dining") == meal["dining"]]
    assert len({row["activity_id"] for row in same_vendor}) == 2
    assert any(row["activity_id"] == meal["activity_id"] for row in same_vendor)
    assert all(row["optional"] and row["fixed_start"] is None for row in same_vendor)


@pytest.mark.parametrize("dish_source", ["itinerary", "preparation", "food_id", "legacy"])
def test_same_day_replan_reuses_one_meal_id_for_two_dishes_at_one_vendor(db_session, planning_catalog, dish_source):
    dumplings, fish = "food_wb_000001", "food_wb_000002"
    db_session.delete(db_session.get(content.FoodSupply, f"supply:{dumplings}:vendor1"))
    db_session.flush()
    selections = [("place:park", "must")]
    doc = document(meal_authorizations=lunch())
    prior = prepared(db_session, selections, doc)
    day, = candidate_days(prior, solved(prior).schedule)
    prior_costs = candidate_costs(prior, [day])
    meal = next(row for row in day["activities"] if row["kind"] == "meal")
    assert meal["dining"] == {"vendor_id": "vendor2", "dish_id": fish}
    old_id = meal["activity_id"]
    legacy_id = old_id.rsplit(":", 1)[0]
    prior_activity = next(row for row in prior["activities"] if row["activity_id"] == old_id)
    detail = prior["activity_details"][old_id]
    if dish_source != "itinerary":
        meal.pop("dining")
    if dish_source != "preparation":
        prior_activity.pop("dining")
    if dish_source != "food_id":
        detail.pop("food_id")
    if dish_source in ("food_id", "legacy"):
        prior["activity_details"][legacy_id] = prior["activity_details"].pop(old_id)
        for row in (meal, prior_activity):
            row["activity_id"] = legacy_id
            if dish_source == "legacy":
                row.pop("meal_pick")
        old_id = legacy_id

    planning_catalog.add(content.FoodSupply, supply_id=f"supply:{dumplings}:vendor2", food_id=dumplings,
                         vendor_id="vendor2", evidence_note="synthetic supplier evidence")
    context = {"base": {"days": [day], "costs": prior_costs}, "base_preparation": prior, "states": {},
               "scope": {"dates": [str(DAY)], "anchor": {**doc["start_point"]["value"], "time": "09:00"}}}
    current = trip_prepared(db_session, selections, doc, replan=context)
    result = solved(current)

    options = [row for row in current["activities"] if row["kind"] == "meal"]
    assert [row["dining"] for row in options] == [
        {"vendor_id": "vendor2", "dish_id": dish_id} for dish_id in (dumplings, fish)]
    reused_dish, new_dish = (dumplings, fish) if dish_source == "legacy" else (fish, dumplings)
    assert {row["dining"]["dish_id"]: row["activity_id"] for row in options} == {
        reused_dish: old_id,
        new_dish: f"{legacy_id}:{new_dish}",
    }
    assert any(row.activity_id in {option["activity_id"] for option in options} for row in result.schedule)
