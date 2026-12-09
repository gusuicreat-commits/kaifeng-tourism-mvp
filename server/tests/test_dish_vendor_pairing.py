"""篮子里同时有一道菜和卖这道菜的店：在这家店吃这道菜，一站同时算两项（总纲第 6 节，用户 2026-12-09 同意）。"""

from sqlalchemy import delete

from bianliang.content import models as m
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.review import review
from tests.planning_helpers import DAY, document, prepared


def meals_doc(**overrides):
    meals = [{"date": str(DAY), "meal": "lunch", "window": {"start": "12:00", "end": "14:00"}, "stay_min": 45},
             {"date": str(DAY), "meal": "dinner", "window": {"start": "17:00", "end": "19:00"}, "stay_min": 45}]
    return document(day_windows={"default": {"start": "09:00", "end": "21:00"}, "overrides": {}},
                    meal_authorizations={"meals": meals, "snack_substitutions": []}, **overrides)


def scheduled_items(snapshot, result):
    chosen = {row.activity_id for row in result.schedule}
    return {item for row in snapshot["activities"] if row["activity_id"] in chosen for item in row["satisfies_items"]}


def eat_activities(snapshot):
    return [row for row in snapshot["activities"] if row["origin"] == "basket"]


def test_dish_and_a_basket_vendor_that_sells_it_become_one_stop(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want")], meals_doc())
    rows = eat_activities(snapshot)
    cake = [row for row in rows if "food:cake" in row["satisfies_items"]]
    # 这道菜只在篮子里这家店吃，不再另排别家（vendor2 也卖 cake）。
    assert cake and all(row["satisfies_items"] == ["vendor:vendor1", "food:cake"] for row in cake)
    assert all(snapshot["activity_details"][row["activity_id"]]["title"] == "vendor1 · cake" for row in cake)
    assert all(row["dining"]["vendor_id"] == "vendor1" for row in rows)

    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible", result
    chosen = {row.activity_id for row in result.schedule}
    basket = [row for row in rows if row["activity_id"] in chosen]
    assert [row["satisfies_items"] for row in basket] == [["vendor:vendor1", "food:cake"]]
    assert scheduled_items(snapshot, result) == {"food:cake", "vendor:vendor1"}
    assert review(snapshot, result.schedule)["confirmable"]


def test_several_basket_dishes_sold_by_the_vendor_are_eaten_in_the_same_stop(db_session, planning_catalog):
    snapshot = prepared(db_session, [("food:cake", "want"), ("food:food_wb_000001", "must"), ("vendor:vendor1", "want")],
                        meals_doc())
    combined = [row for row in eat_activities(snapshot) if len(row["satisfies_items"]) > 1]
    assert combined and all(row["satisfies_items"] == ["vendor:vendor1", "food:cake", "food:food_wb_000001"]
                            for row in combined)
    titles = {snapshot["activity_details"][row["activity_id"]]["title"] for row in combined}
    assert titles == {"vendor1 · cake、food_wb_000001"}
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible", result
    assert scheduled_items(snapshot, result) == {"food:cake", "food:food_wb_000001", "vendor:vendor1"}


def test_dish_falls_back_to_other_shops_when_the_basket_vendor_cannot_open_that_day(db_session, planning_catalog):
    db_session.execute(delete(m.OpeningRule).where(m.OpeningRule.place_id == "restaurant1"))
    snapshot = prepared(db_session, [("food:cake", "want"), ("vendor:vendor1", "want")], meals_doc())
    cake = [row for row in eat_activities(snapshot) if "food:cake" in row["satisfies_items"]]
    assert cake and all(row["satisfies_items"] == ["food:cake"] and row["dining"]["vendor_id"] == "vendor2" for row in cake)


def test_backup_vendor_or_unrelated_vendor_does_not_pair(db_session, planning_catalog):
    for selections in ([("food:cake", "want"), ("vendor:vendor1", "backup")],
                       [("food:food_wb_000002", "want"), ("vendor:vendor1", "want")]):
        snapshot = prepared(db_session, selections, meals_doc())
        assert all(len(row["satisfies_items"]) == 1 for row in eat_activities(snapshot))
