"""篮子里同时有一道菜和卖这道菜的店：在这家店吃这道菜，一站同时算两项（总纲第 6 节，用户 2026-12-09 同意）。"""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete

from bianliang.content import models as m
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.costs import apply_payments
from bianliang.planning.review import review
from tests.planning_helpers import DAY, PlanningCatalog, document, prepared
from tests.test_multiday import overnight, trip_prepared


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
