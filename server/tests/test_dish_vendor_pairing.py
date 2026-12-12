"""篮子里同时有一道菜和卖这道菜的店：在这家店吃这道菜，一站同时算两项（总纲第 6 节，用户 2026-12-09 同意）。"""

from datetime import timedelta
from uuid import uuid4

from ortools.sat.python import cp_model
from sqlalchemy import delete

from bianliang.content import models as m
from bianliang.planner.contract import PlannerInput
from bianliang.planner.money import money_solution
from bianliang.planner.solver import build_model, keep_alternatives, meal_solution, satisfied_items, solve
from bianliang.planning.costs import apply_payments
from bianliang.planning.replan import alternatives_used
from bianliang.planning.review import review
from bianliang.planning.service import alternative_used, interest_outcomes
from tests.planning_helpers import DAY, PlanningCatalog, document, prepared
from tests.test_multiday import overnight, trip_document, trip_prepared


def meals_doc(start="09:00", end="21:00", **overrides):
    meals = [{"date": str(DAY), "meal": "lunch", "window": {"start": "12:00", "end": "14:00"}, "stay_min": 45},
             {"date": str(DAY), "meal": "dinner", "window": {"start": "17:00", "end": "19:00"}, "stay_min": 45}]
    return document(day_windows={"default": {"start": start, "end": end}, "overrides": {}},
                    meal_authorizations={"meals": meals, "snack_substitutions": []}, **overrides)


def solved(snapshot):
    assert snapshot["business_result"] is None, snapshot["gaps"]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible", result
    return result


def chosen_stops(snapshot, result):
    chosen = {row.activity_id for row in result.schedule}
    return [row for row in snapshot["activities"] if row["activity_id"] in chosen and row["origin"] == "basket"]


def test_dish_and_a_basket_vendor_that_sells_it_become_one_stop(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want")], meals_doc())
    combined = [row for row in snapshot["activities"] if len(row["satisfies_items"]) > 1]
    assert combined and all(row["satisfies_items"] == ["vendor:vendor1", "food:cake"] for row in combined)
    assert all(snapshot["activity_details"][row["activity_id"]]["title"] == "vendor1 · cake" for row in combined)
    # 这道菜在别家（vendor2 也卖）的选项保留，作为这家店排不下时的退路。
    assert any(row["satisfies_items"] == ["food:cake"] and row["dining"]["vendor_id"] == "vendor2"
               for row in snapshot["activities"])

    result = solved(snapshot)
    assert [row["satisfies_items"] for row in chosen_stops(snapshot, result)] == [["vendor:vendor1", "food:cake"]]
    assert review(snapshot, result.schedule)["confirmable"]


def test_must_vendor_and_must_dish_are_never_split_across_two_shops(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "must")], meals_doc())
    result = solved(snapshot)
    assert [row["satisfies_items"] for row in chosen_stops(snapshot, result)] == [["vendor:vendor1", "food:cake"]]


def test_several_basket_dishes_sold_by_the_vendor_are_eaten_in_the_same_stop(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("food:food_wb_000001", "must"), ("vendor:vendor1", "want")],
                        meals_doc())
    combined = [row for row in snapshot["activities"] if len(row["satisfies_items"]) > 1]
    assert combined and all(row["satisfies_items"] == ["vendor:vendor1", "food:cake", "food:food_wb_000001"]
                            for row in combined)
    assert {snapshot["activity_details"][row["activity_id"]]["title"] for row in combined} == {"vendor1 · cake、food_wb_000001"}
    result = solved(snapshot)
    assert [row["satisfies_items"] for row in chosen_stops(snapshot, result)] == [
        ["vendor:vendor1", "food:cake", "food:food_wb_000001"]]


def test_dish_goes_to_another_shop_when_the_basket_vendor_cannot_fit_the_day(db_session, planning_catalog):
    # 店当天有营业记录、但不在游玩时段里：这道菜照常去别家吃，不因合并而排不出方案。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant1"))
    PlanningCatalog(db_session).opening("restaurant1", "17:00", "20:00", identity="evening:restaurant1")
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want")], meals_doc(end="13:00"))
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert [(row["satisfies_items"], row["dining"]["vendor_id"]) for row in stops] == [(["food:cake"], "vendor2")]


def test_dish_falls_back_when_the_basket_vendor_has_no_opening_that_day(db_session, planning_catalog):
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant1"))
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want")], meals_doc())
    cake = [row for row in snapshot["activities"] if "food:cake" in row["satisfies_items"]]
    assert cake and all(row["satisfies_items"] == ["food:cake"] and row["dining"]["vendor_id"] == "vendor2" for row in cake)


def test_backup_vendor_or_unrelated_vendor_does_not_pair(db_session, planning_catalog):
    for selections in ([("food:cake", "want"), ("vendor:vendor1", "backup")],
                       [("food:food_wb_000002", "want"), ("vendor:vendor1", "want")]):
        snapshot = prepared(db_session, selections, meals_doc())
        assert all(len(row["satisfies_items"]) <= 1 for row in snapshot["activities"])


def test_booked_dish_can_be_kept_by_the_combined_stop(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    commitment = {"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "food:cake", "date": str(second)}
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want")], nights=[overnight()],
                             commitments=[commitment])
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert [(row["satisfies_items"], row["date"]) for row in stops] == [(["vendor:vendor1", "food:cake"], str(second))]


def test_payment_recorded_on_either_item_covers_the_combined_stop():
    item = {"activity_id": "a", "item_id": "vendor:vendor1", "covered_items": ["vendor:vendor1", "food:cake"],
            "date": str(DAY), "category": "food", "amount_minor": 10000, "known": True}
    for covered in ("food:cake", "vendor:vendor1"):
        record = {"expense_id": uuid4(), "kind": "payment", "expense_revision": 1, "amount_minor": 10000,
                  "category": "food", "covered_dates": [str(DAY)], "covered_item_id": covered}
        paid, = apply_payments([dict(item)], [record])
        assert paid["amount_minor"] == 0 and paid["reason"] == "covered_by_expense"


def test_two_must_shops_selling_the_same_must_dish_still_plan(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "must"), ("vendor:vendor2", "must")],
                        meals_doc())
    result = solved(snapshot)
    stops = sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result))
    # 两家必去都去，这道菜在其中一家吃。
    assert stops in ([["vendor:vendor1"], ["vendor:vendor2", "food:cake"]], [["vendor:vendor1", "food:cake"], ["vendor:vendor2"]])


def test_combined_stop_keeps_the_longest_saved_stay(db_session, planning_catalog):
    doc = meals_doc(visit_durations={"vendor:vendor1": {"minutes": 45}, "food:cake": {"minutes": 90}})
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "must")], doc)
    combined = [row for row in snapshot["activities"] if len(row["satisfies_items"]) > 1]
    assert combined and all(row["duration_min"] == 90 for row in combined)
    result = solved(snapshot)
    combined_ids = {row["activity_id"] for row in combined}
    stop, = [row for row in result.schedule if row.activity_id in combined_ids]
    assert stop.end - stop.start == 90 and review(snapshot, result.schedule)["confirmable"]
    short = [row.model_copy(update={"end": row.start + 45}) if row is stop else row for row in result.schedule]
    assert any(issue["code"] == "user_duration" and issue.get("item_id") == "food:cake"
               for issue in review(snapshot, short)["issues"])


def test_dish_and_shop_booked_on_different_days_still_prepare(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    planning_catalog.opening("restaurant2", day=second)
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "food:cake", "date": str(DAY)},
                   {"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "vendor:vendor1", "date": str(second)}]
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "must")], nights=[overnight()],
                             commitments=commitments)
    result = solved(snapshot)
    stops = {(row["date"], tuple(row["satisfies_items"])) for row in chosen_stops(snapshot, result)}
    assert stops == {(str(DAY), ("food:cake",)), (str(second), ("vendor:vendor1",))}


def test_go_eat_here_saves_dish_and_shop_together_or_not_at_all(client, imported_data):
    from tests.test_workspace import BASE, OWNER, create_trip

    trip = create_trip(client)
    url = f"{BASE}/{trip['trip_id']}/basket/items"
    failed = client.put(f"{url}/vendor:missing", params={"with_item_id": "food:f1"},
                        json={"expected_revision": 0, "priority": "must"}, headers=OWNER)
    assert failed.status_code == 422
    unchanged = client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()
    assert unchanged["basket_revision"] == 0 and not unchanged["basket"]["eat"]["must"]
    saved = client.put(f"{url}/vendor:v1", params={"with_item_id": "food:f1"},
                       json={"expected_revision": 0, "priority": "must"}, headers=OWNER)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["basket_revision"] == 2
    assert sorted(row["item_id"] for row in body["basket"]["eat"]["must"]) == ["food:f1", "vendor:v1"]


def outcome_of(snapshot, result, item_id):
    return next(row for row in interest_outcomes(snapshot, result) if row["item_id"] == item_id)


def test_two_wanted_shops_for_one_dish_are_alternatives(db_session, planning_catalog):
    # 用户 2026-12-12 同意：同一道菜存了几家想去的店，只去最合适的一家，另几家作备选，不再多排一顿。
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                        meals_doc())
    sellers = {row["item_id"] for row in snapshot["activities"] if len(row["satisfies_items"]) > 1}
    assert sellers == {"vendor:vendor1", "vendor:vendor2"}
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert len(stops) == 1 and stops[0]["satisfies_items"][1:] == ["food:cake"]
    used = stops[0]["item_id"]
    other = ({"vendor:vendor1", "vendor:vendor2"} - {used}).pop()
    assert outcome_of(snapshot, result, used)["status"] == "scheduled"
    assert outcome_of(snapshot, result, other) == {
        "item_id": other, "priority": "want", "group": "eat", "status": "alternative_not_used", "reason": "alternative_not_used",
        "reason_text": f"已安排在{used.split(':')[1]}吃cake，{other.split(':')[1]}作为备选不再安排。",
        "alternative_for": [{"item_id": used, "dish": "food:cake"}]}
    assert review(snapshot, result.schedule)["confirmable"]


def test_must_shop_is_kept_and_the_wanted_shop_is_the_alternative(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "must")],
                        meals_doc())
    result = solved(snapshot)
    assert [row["satisfies_items"] for row in chosen_stops(snapshot, result)] == [["vendor:vendor2", "food:cake"]]
    assert outcome_of(snapshot, result, "vendor:vendor1")["status"] == "alternative_not_used"


def test_shop_with_its_own_basket_dish_is_not_an_alternative(db_session, planning_catalog):
    # vendor2 还卖篮子里只有它卖的 food_wb_000002，不算备选，照常安排。
    snapshot = prepared(db_session, [("food:cake", "want"), ("food:food_wb_000002", "want"),
                                     ("vendor:vendor1", "want"), ("vendor:vendor2", "want")], meals_doc())
    result = solved(snapshot)
    assert outcome_of(snapshot, result, "vendor:vendor2")["status"] == "scheduled"
    assert outcome_of(snapshot, result, "food:food_wb_000002")["status"] == "scheduled"


def test_without_the_dish_in_the_basket_shops_are_planned_on_their_own(db_session, planning_catalog):
    # 用户 2026-12-12 同意：只存了几家店、没存那道菜时，看不出是备选，每家照常安排。
    snapshot = prepared(db_session, [("vendor:vendor1", "want"), ("vendor:vendor2", "want")], meals_doc())
    result = solved(snapshot)
    assert {row["item_id"] for row in chosen_stops(snapshot, result)} == {"vendor:vendor1", "vendor:vendor2"}


def alternative_context(state=None, *, base_status="alternative_not_used"):
    day1, day2 = str(DAY), str(DAY + timedelta(days=1))
    stop = {"activity_id": "a1", "date": day1, "item_id": "vendor:vendor1", "satisfies_items": ["vendor:vendor1", "food:cake"]}
    outcome = {"item_id": "vendor:vendor2", "status": base_status,
               "alternative_for": [{"item_id": "vendor:vendor1", "dish": "food:cake"}]}
    return {"base": {"days": [{"date": day1, "activities": [stop]}, {"date": day2, "activities": []}], "interest_outcomes": [outcome]},
            "scope": {"dates": [day2]}, "states": {"a1": {"state": state}} if state else {}}


def basket(*rows):
    return [{"item_id": item, "priority": priority} for item, priority in rows]


def test_replan_keeps_the_original_alternative_while_the_shop_used_is_kept():
    entries = basket(("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want"))
    assert alternatives_used(alternative_context(), entries) == {"vendor:vendor2": [("vendor:vendor1", "food:cake")]}
    # 当时去的那一站被跳过、原行程里它不是备选、或现在改成了必去时，照常安排。
    assert alternatives_used(alternative_context("skipped"), entries) == {}
    assert alternatives_used(alternative_context(base_status="scheduled"), entries) == {}
    must = basket(("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "must"))
    assert alternatives_used(alternative_context(), must) == {}


def test_two_must_shops_with_their_own_dishes_share_a_dish_without_conflict(db_session, planning_catalog):
    # vendor1 卖 cake、food_wb_000001，vendor2 卖 cake、food_wb_000002，全是必吃 / 必去：cake 只在其中一家吃，仍能排出。
    selections = [("food:cake", "must"), ("food:food_wb_000001", "must"), ("food:food_wb_000002", "must"),
                  ("vendor:vendor1", "must"), ("vendor:vendor2", "must")]
    snapshot = prepared(db_session, selections, meals_doc())
    result = solved(snapshot)
    stops = sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result))
    assert stops in ([["vendor:vendor1", "food:cake", "food:food_wb_000001"], ["vendor:vendor2", "food:food_wb_000002"]],
                     [["vendor:vendor1", "food:food_wb_000001"], ["vendor:vendor2", "food:cake", "food:food_wb_000002"]])
    assert review(snapshot, result.schedule)["confirmable"]


def test_three_must_shops_selling_dishes_crosswise_still_plan(db_session, planning_catalog):
    # 甲在 1、3 号店，乙在 1、2 号店，丙在 2、3 号店，全是必吃 / 必去：每道菜各在一家吃，仍能排出。
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    planning_catalog.opening("restaurant3")
    planning_catalog.vendor("vendor3", "restaurant3")
    for dish, vendors in (("dish_a", ["vendor1", "vendor3"]), ("dish_b", ["vendor1", "vendor2"]), ("dish_c", ["vendor2", "vendor3"])):
        planning_catalog.food(dish, vendors)
    selections = [(f"food:{dish}", "must") for dish in ("dish_a", "dish_b", "dish_c")] + [
        (f"vendor:vendor{index}", "must") for index in (1, 2, 3)]
    snapshot = prepared(db_session, selections, meals_doc())
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert sorted(row["item_id"] for row in stops) == ["vendor:vendor1", "vendor:vendor2", "vendor:vendor3"]
    eaten = [item for row in stops for item in row["satisfies_items"] if item.startswith("food:")]
    assert sorted(eaten) == ["food:dish_a", "food:dish_b", "food:dish_c"]
    assert review(snapshot, result.schedule)["confirmable"]


def test_two_booked_shops_for_one_dish_are_both_kept(db_session, planning_catalog):
    # 两家想去的店都已预约：一定都去，不互相当备选；这道菜只在其中一家吃。
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": f"vendor:vendor{index}", "date": str(DAY)}
                   for index in (1, 2)]
    snapshot = trip_prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             document(), commitments=commitments)
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert sorted(row["item_id"] for row in stops) == ["vendor:vendor1", "vendor:vendor2"]
    assert [item for row in stops for item in row["satisfies_items"]].count("food:cake") == 1


def test_six_must_dishes_across_three_shops_with_own_and_shared_dishes_still_plan(db_session, planning_catalog):
    # 1 号店卖 own1、甲、乙，2 号店卖 own2、乙、丙，3 号店卖 own3、丙、甲，全是必吃 / 必去：各吃独有菜加一道共享菜即可。
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    planning_catalog.opening("restaurant3")
    planning_catalog.vendor("vendor3", "restaurant3")
    menus = {"own1": ["vendor1"], "own2": ["vendor2"], "own3": ["vendor3"], "dish_a": ["vendor1", "vendor3"],
             "dish_b": ["vendor1", "vendor2"], "dish_c": ["vendor2", "vendor3"]}
    for dish, vendors in menus.items():
        planning_catalog.food(dish, vendors)
    selections = [(f"food:{dish}", "must") for dish in menus] + [(f"vendor:vendor{index}", "must") for index in (1, 2, 3)]
    snapshot = prepared(db_session, selections, meals_doc())
    result = solved(snapshot)
    eaten = [item for row in chosen_stops(snapshot, result) for item in row["satisfies_items"] if item.startswith("food:")]
    assert sorted(eaten) == sorted(f"food:{dish}" for dish in menus)
    assert review(snapshot, result.schedule)["confirmable"]


def test_booking_only_the_dish_keeps_the_shops_as_alternatives(db_session, planning_catalog):
    # 只预约了这道菜、没预约店：两家店仍互为备选，不会各排一顿。
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "food:cake", "date": str(DAY)}]
    snapshot = trip_prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             document(), commitments=commitments)
    result = solved(snapshot)
    assert len(chosen_stops(snapshot, result)) == 1


def test_a_shop_visited_on_another_day_does_not_make_this_one_an_alternative(db_session, planning_catalog):
    # cake 指定第一天吃，vendor1 独有的 food_wb_000001 指定第二天吃：第二天去 vendor1 不能把第一天的 vendor2 判成备选。
    second = DAY + timedelta(days=1)
    for identity in ("restaurant1", "restaurant2", "start", "end"):
        planning_catalog.opening(identity, day=second)
    doc = trip_document(day_assignments={"food:cake": str(DAY), "food:food_wb_000001": str(second)},
                        visit_durations={"vendor:vendor1": {"minutes": 45}, "vendor:vendor2": {"minutes": 45},
                                         "food:cake": {"minutes": 45}, "food:food_wb_000001": {"minutes": 45}})
    selections = [("food:cake", "want"), ("food:food_wb_000001", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")]
    snapshot = trip_prepared(db_session, selections, doc, nights=[overnight()])
    result = solved(snapshot)
    outcomes = {row["item_id"]: row["status"] for row in interest_outcomes(snapshot, result)}
    assert outcomes == {item: "scheduled" for item, _ in selections}


def test_meal_alternative_keeps_the_shop_used_as_an_alternative(db_session, planning_catalog):
    # 省钱方案沿用主方案的去处：备选店在主方案里算满足、没去，另算时不能因此自相矛盾。
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                        meals_doc())
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    primary = solved(snapshot)
    alternative = meal_solution(problem, primary, budget_seconds=10)
    assert alternative.status == "feasible", alternative
    assert {row.activity_id for row in alternative.schedule} & {row["activity_id"] for row in chosen_stops(snapshot, primary)}


def test_money_and_pace_trials_accept_the_alternative_shop(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                        meals_doc())
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    primary = solved(snapshot)
    found = money_solution(problem, primary, None, None, budget_seconds=10)
    assert found is not None
    money, _ = found
    # 省钱方案不把用的店和备选店互换。
    by_id = {row["activity_id"]: row for row in snapshot["activities"]}
    stores = lambda result: {by_id[row.activity_id]["item_id"] for row in result.schedule if by_id[row.activity_id]["origin"] == "basket"}
    assert stores(money) == stores(primary)


def test_a_booked_shop_that_cannot_fit_the_dish_does_not_make_the_other_an_alternative(db_session, planning_catalog):
    # vendor2 已预约、只开 12:00–13:00，放不下 90 分钟的 cake：去 vendor2 不能把 vendor1 判成备选，cake 在 vendor1 吃。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant2"))
    planning_catalog.opening("restaurant2", "12:00", "13:00", identity="short:restaurant2")
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "vendor:vendor2", "date": str(DAY)}]
    doc = document(day_windows={"default": {"start": "09:00", "end": "21:00"}, "overrides": {}},
                   visit_durations={"vendor:vendor1": {"minutes": 45}, "vendor:vendor2": {"minutes": 45}, "food:cake": {"minutes": 90}})
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             doc, commitments=commitments)
    result = solved(snapshot)
    assert sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result)) == [
        ["vendor:vendor1", "food:cake"], ["vendor:vendor2"]]


def test_combined_stop_keeps_every_dish_for_diet_notes(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("food:food_wb_000002", "want"), ("vendor:vendor2", "want")], meals_doc())
    combined = [row for row in snapshot["activities"] if row["satisfies_items"] == ["vendor:vendor2", "food:cake", "food:food_wb_000002"]]
    assert combined and all(snapshot["activity_details"][row["activity_id"]]["food_ids"] == ["cake", "food_wb_000002"] for row in combined)


def test_keeping_the_primary_plan_also_keeps_which_shop_is_the_alternative(db_session, planning_catalog):
    # 省钱方案、补饭方案、节奏试算沿用主方案时，不能把用的店和备选店互换。
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                        meals_doc())
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    primary = solved(snapshot)
    used = chosen_stops(snapshot, primary)[0]["item_id"]
    other = ({"vendor:vendor1", "vendor:vendor2"} - {used}).pop()
    model = build_model(problem)
    present = {row.activity_id for row in primary.schedule}
    for item, selected in model.selected.items():
        model.cp.add(selected == int(item in satisfied_items(model, present)))
    keep_alternatives(model, present)
    model.cp.add(sum(model.intervals[row.activity_id].present for row in problem.activities if other in row.satisfies_items) == 1)
    assert cp_model.CpSolver().solve(model.cp) == cp_model.INFEASIBLE


def test_dish_eaten_alone_at_a_basket_shop_does_not_make_another_shop_the_alternative(db_session, planning_catalog):
    # 只单吃这道菜的一站（不算去过这家店）留着作退路；它不能让别家变成备选——只有“在篮子里的店吃这道菜”的一站才算。
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")], meals_doc())
    alone = [row for row in snapshot["activities"] if row["satisfies_items"] == ["food:cake"]]
    assert {row["dining"]["vendor_id"] for row in alone} == {"vendor1", "vendor2"}
    model = build_model(PlannerInput.model_validate(snapshot["planner_input"]))
    present = {row["activity_id"] for row in alone[:1]}
    assert satisfied_items(model, present) == {"food:cake"}


def test_must_dish_still_fits_when_the_shop_cannot_also_take_the_longer_wanted_dish(db_session, planning_catalog):
    # 只有 vendor1 卖两道菜：必吃的 30 分钟、想吃的 90 分钟，出游只有 60 分钟——必吃的菜仍能单独排上。
    planning_catalog.food("pie", ["vendor1"])
    doc = document(day_windows={"default": {"start": "11:00", "end": "12:00"}, "overrides": {}},
                   visit_durations={"food:food_wb_000001": {"minutes": 30}, "food:pie": {"minutes": 90},
                                    "vendor:vendor1": {"minutes": 30}})
    snapshot = prepared(db_session, [("food:food_wb_000001", "must"), ("food:pie", "want"), ("vendor:vendor1", "want")], doc)
    result = solved(snapshot)
    assert "food:food_wb_000001" in {item for row in chosen_stops(snapshot, result) for item in row["satisfies_items"]}


def test_dish_booked_on_another_day_than_its_only_basket_shop_still_plans(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("restaurant1", day=second)
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "food:food_wb_000001", "date": str(DAY)},
                   {"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "vendor:vendor1", "date": str(second)}]
    snapshot = trip_prepared(db_session, [("food:food_wb_000001", "must"), ("vendor:vendor1", "must")], nights=[overnight()],
                             commitments=commitments)
    result = solved(snapshot)
    stops = {(row["date"], tuple(row["satisfies_items"])) for row in chosen_stops(snapshot, result)}
    assert stops == {(str(DAY), ("food:food_wb_000001",)), (str(second), ("vendor:vendor1",))}


def test_soft_diet_keeps_two_must_shops_selling_only_the_same_dish_plannable(db_session, planning_catalog):
    # “尽量不吃猪肉”（软忌口）时，两家只卖同一道必吃菜的必去店仍能各去各的，这道菜在其中一家吃。
    for index in (3, 4):
        planning_catalog.place(f"restaurant{index}", "restaurant", catalog=False)
        planning_catalog.opening(f"restaurant{index}")
        planning_catalog.vendor(f"vendor{index}", f"restaurant{index}")
    planning_catalog.food("pie", ["vendor3", "vendor4"])
    soft = {"state": "value", "value": [{"text": "尽量不吃猪肉", "excludes": ["pork"]}], "strength": "soft"}
    snapshot = prepared(db_session, [("food:pie", "must"), ("vendor:vendor3", "must"), ("vendor:vendor4", "must")],
                        meals_doc(dietary_exclusions=soft))
    result = solved(snapshot)
    stops = chosen_stops(snapshot, result)
    assert sorted(row["item_id"] for row in stops) == ["vendor:vendor3", "vendor:vendor4"]
    assert [item for row in stops for item in row["satisfies_items"]].count("food:pie") == 1


def test_a_booked_shop_outside_the_trip_window_for_the_dish_does_not_make_the_other_an_alternative(db_session, planning_catalog):
    # 出游 09:00–13:00，已预约的 vendor2 12:00 才开门，放不下 90 分钟的 cake：cake 仍可上午在 vendor1 吃。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant2"))
    planning_catalog.opening("restaurant2", "12:00", "20:00", identity="noon:restaurant2")
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "vendor:vendor2", "date": str(DAY)}]
    doc = document(day_windows={"default": {"start": "09:00", "end": "13:00"}, "overrides": {}},
                   visit_durations={"vendor:vendor1": {"minutes": 45}, "vendor:vendor2": {"minutes": 45}, "food:cake": {"minutes": 90}})
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             doc, commitments=commitments)
    result = solved(snapshot)
    assert sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result)) == [
        ["vendor:vendor1", "food:cake"], ["vendor:vendor2"]]


def test_a_booked_shop_reached_too_late_for_the_dish_does_not_make_the_other_an_alternative(db_session, planning_catalog):
    # 09:00 出发、到已预约的 vendor2 要 5 分钟，它 10:30 关门，放不下 90 分钟的 cake；vendor1 11:00 开门，cake 在那吃。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id.in_(["restaurant1", "restaurant2"])))
    planning_catalog.opening("restaurant2", "09:00", "10:30", identity="early:restaurant2")
    planning_catalog.opening("restaurant1", "11:00", "20:00", identity="late:restaurant1")
    commitments = [{"commitment_id": str(uuid4()), "kind": "booked_activity", "item_id": "vendor:vendor2", "date": str(DAY)}]
    doc = document(day_windows={"default": {"start": "09:00", "end": "21:00"}, "overrides": {}},
                   visit_durations={"vendor:vendor1": {"minutes": 45}, "vendor:vendor2": {"minutes": 45}, "food:cake": {"minutes": 90}})
    snapshot = trip_prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             doc, commitments=commitments)
    result = solved(snapshot)
    assert sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result)) == [
        ["vendor:vendor1", "food:cake"], ["vendor:vendor2"]]


def test_a_must_shop_that_cannot_fit_the_dish_does_not_stop_eating_it_elsewhere(db_session, planning_catalog):
    # vendor2 必去、只开 60 分钟，放不下 90 分钟的 cake：去 vendor2 不妨碍在 vendor1（篮子外的店）吃 cake。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant2"))
    planning_catalog.opening("restaurant2", "12:00", "13:00", identity="short:restaurant2")
    doc = document(day_windows={"default": {"start": "09:00", "end": "21:00"}, "overrides": {}},
                   visit_durations={"vendor:vendor2": {"minutes": 45}, "food:cake": {"minutes": 90}})
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor2", "must")], doc)
    result = solved(snapshot)
    stops = sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result))
    assert stops == [["food:cake"], ["vendor:vendor2"]]


def test_a_must_shop_whose_hours_end_soon_after_the_trip_starts_does_not_stop_eating_the_dish_elsewhere(db_session, planning_catalog):
    # 11:30 才出发，vendor2 必去、12:00 关门，放不下 90 分钟的 cake：去 vendor2 不妨碍在 vendor1（篮子外的店）吃 cake。
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant2"))
    planning_catalog.opening("restaurant2", "08:00", "12:00", identity="morning:restaurant2")
    doc = document(day_windows={"default": {"start": "11:30", "end": "21:00"}, "overrides": {}},
                   visit_durations={"vendor:vendor2": {"minutes": 20}, "food:cake": {"minutes": 90}})
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor2", "must")], doc)
    result = solved(snapshot)
    assert sorted(row["satisfies_items"] for row in chosen_stops(snapshot, result)) == [["food:cake"], ["vendor:vendor2"]]


def food_payment(item_id, amount_minor):
    return {"expense_id": str(uuid4()), "expense_revision": 1, "kind": "payment", "amount_minor": amount_minor, "currency": "CNY",
            "category": "food", "covered_dates": [str(DAY)], "covered_item_id": item_id, "covered_label": item_id,
            "payment_scope": "full", "outstanding_minor": None, "corrects_expense_id": None, "refund_of_expense_id": None}


def test_a_paid_shop_is_never_the_alternative(db_session, planning_catalog):
    # 记过付款的店和已预约的一样一定去，不作备选；否则付过的钱对不上，还会多算待付。按真实的付款记录判断。
    snapshot = trip_prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")],
                             meals_doc(), expense_context={"records": [food_payment("vendor:vendor2", 10000)]})
    assert snapshot["planner_input"]["paid_items"] == ["vendor:vendor2"]
    model = build_model(PlannerInput.model_validate(snapshot["planner_input"]))
    assert set(model.alternative_used) == {"vendor:vendor1"}
    result = solved(snapshot)
    assert "vendor:vendor2" in {row["item_id"] for row in chosen_stops(snapshot, result)}
    assert outcome_of(snapshot, result, "vendor:vendor2")["status"] == "scheduled"
    # 退了款的不算付过。
    refund = {**food_payment("vendor:vendor2", 10000), "kind": "refund"}
    payment = food_payment("vendor:vendor2", 10000)
    refund.update(expense_id=str(uuid4()), expense_revision=2, refund_of_expense_id=payment["expense_id"])
    from bianliang.planning.costs import paid_items
    assert paid_items({"records": [payment, refund]}) == []


def test_a_shop_used_as_the_alternative_gets_no_system_meal_either(db_session, planning_catalog):
    # 作备选的店连系统补饭也不去：否则兴趣去向写“不再安排”却去了，按这家店记的付款也抵不上这顿。
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")], meals_doc())
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    meals = [row for row in problem.activities if row.origin == "system" and row.dining and row.dining.vendor_id == "vendor2"]
    assert meals and not any("payment_item_id" in snapshot["activity_details"][row.activity_id] for row in meals)
    model = build_model(problem)
    model.cp.add(model.alternative_used["vendor:vendor2"] == 1)
    model.cp.add(sum(model.intervals[row.activity_id].present for row in meals) == 1)
    assert cp_model.CpSolver().solve(model.cp) == cp_model.INFEASIBLE
    present = {row.activity_id for row in problem.activities if row.satisfies_items == ["vendor:vendor1", "food:cake"]}
    assert "vendor:vendor2" in satisfied_items(model, set(list(present)[:1]))
    assert "vendor:vendor2" not in satisfied_items(model, set(list(present)[:1]) | {meals[0].activity_id})


def test_a_dish_eaten_alone_at_the_shop_also_counts_as_going_there():
    # 在这家店单吃一道菜（不算去过这家店的一站）也算去了：这家不能同时写成“作为备选不再安排”。
    from bianliang.planner.policy import other_meals_at

    rows = [{"activity_id": "b", "item_id": "vendor:b", "origin": "basket", "dining": {"vendor_id": "vb"}},
            {"activity_id": "y", "item_id": "food:y", "origin": "basket", "dining": {"vendor_id": "vb"}},
            {"activity_id": "s", "item_id": None, "origin": "system", "dining": {"vendor_id": "vb"}},
            {"activity_id": "x", "item_id": "food:x", "origin": "basket", "dining": {"vendor_id": "va"}}]
    assert [row["activity_id"] for row in other_meals_at(rows, "vendor:b")] == ["y", "s"]


def test_a_shop_whose_dish_is_eaten_elsewhere_can_still_be_visited_for_a_meal(db_session, planning_catalog):
    # 作备选只是第 5 节第 6 层的偏好：吃饭、想去要用到这家时，cake 在 vendor1 吃，vendor2 照样能去。
    snapshot = prepared(db_session, [("food:cake", "must"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want")], meals_doc())
    problem = PlannerInput.model_validate(snapshot["planner_input"])
    model = build_model(problem)
    present = lambda items: sum(model.intervals[row.activity_id].present for row in problem.activities if row.satisfies_items == items)
    model.cp.add(present(["vendor:vendor1", "food:cake"]) == 1)
    model.cp.add(present(["vendor:vendor2"]) == 1)
    assert cp_model.CpSolver().solve(model.cp) in (cp_model.OPTIMAL, cp_model.FEASIBLE)


def test_replan_does_not_keep_the_alternative_once_the_basket_has_another_dish_it_sells(db_session, planning_catalog):
    # 途中重排时篮子里新放了一道这家也卖、别家不卖的菜：不再沿用备选，这家照常和菜一起排（付款也能对上）。
    from bianliang.planning.replan import basket_dishes_sold
    from tests.planning_helpers import load_facts

    entries = basket(("food:cake", "want"), ("food:food_wb_000002", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want"))
    sold = basket_dishes_sold(entries, load_facts(db_session), [DAY], meals_doc())
    assert sold == {"vendor:vendor1": {"food:cake"}, "vendor:vendor2": {"food:cake", "food:food_wb_000002"}}
    # 忌口排除的菜不算这家另卖的菜。
    rows = load_facts(db_session)
    rows["food"]["food_wb_000002"] = {**rows["food"]["food_wb_000002"], "diet_labels": {"tags": {"pork": "contains"}}}
    rows["food"]["cake"] = {**rows["food"]["cake"], "diet_labels": {"tags": {"pork": "absent"}}}
    no_pork = meals_doc(dietary_exclusions={"state": "value", "value": [{"text": "不吃猪肉", "excludes": ["pork"]}], "strength": "hard"})
    assert basket_dishes_sold(entries, rows, [DAY], no_pork)["vendor:vendor2"] == {"food:cake"}
    backup = basket(("food:cake", "want"), ("food:food_wb_000002", "backup"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want"))
    assert basket_dishes_sold(backup, load_facts(db_session), [DAY], meals_doc()) == {"vendor:vendor1": {"food:cake"}, "vendor:vendor2": {"food:cake"}}
    assert alternatives_used(alternative_context(), entries, (), sold) == {}
    assert alternatives_used(alternative_context(), entries, (), {"vendor:vendor2": {"food:cake"}}) == {
        "vendor:vendor2": [("vendor:vendor1", "food:cake")]}


def test_replan_does_not_keep_a_shop_paid_since_as_the_alternative():
    entries = basket(("food:cake", "want"), ("vendor:vendor1", "want"), ("vendor:vendor2", "want"))
    assert alternatives_used(alternative_context(), entries, ["vendor:vendor2"]) == {}


def test_no_alternative_reading_without_a_planner_input():
    # 营业检查提前判冲突时没有求解输入，兴趣去向照常生成。
    assert alternative_used({"planner_input": None, "activities": []}, None, "vendor:vendor1") is None


def test_shop_only_visit_with_the_paired_dish_exists_only_when_another_basket_shop_sells_it(db_session, planning_catalog):
    soft = {"state": "value", "value": [{"text": "尽量不吃猪肉", "excludes": ["pork"]}], "strength": "soft"}
    single = prepared(db_session, [("food:food_wb_000001", "want"), ("vendor:vendor1", "must")], meals_doc(dietary_exclusions=soft))
    assert not [row for row in single["activities"] if row["activity_id"].endswith(":alone")]
    shared = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "must"), ("vendor:vendor2", "must")],
                      meals_doc(dietary_exclusions=soft))
    alone = [row for row in shared["activities"] if row["activity_id"].endswith(":alone")]
    assert alone and all(len(row["satisfies_items"]) == 1 and " · " not in shared["activity_details"][row["activity_id"]]["title"]
                         for row in alone)
