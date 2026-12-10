"""篮子里的一道菜能去的店太多时只留最顺路的几家（总纲第 6 节）。"""
from dataclasses import replace

import pytest

from bianliang.content import models as content
from bianliang.planning import prepare as prepare_module
from tests.planning_helpers import DAY, document, prepared
from tests.test_multiday_costs import BUDGET
from tests.test_replan_s10 import fixed_today, formal, job_result, replan, saved_candidate  # noqa: F401
from tests.planning_helpers import worker


def place_at(catalog, place_id, lat, lon):
    row = catalog.session.get(content.Place, place_id)
    row.latitude, row.longitude, row.coordinate_system = lat, lon, "gcj02"
    catalog.session.flush()


@pytest.fixture
def limit(monkeypatch):
    def set_limit(value):
        monkeypatch.setattr(prepare_module, "POLICY", replace(prepare_module.POLICY, basket_dish_vendor_limit=value))
    return set_limit


def cake_vendors(snapshot):
    return {snapshot["activity_details"][row["activity_id"]]["vendor_id"] for row in snapshot["activities"]
            if row["item_id"] == "food:cake"}


def test_keeps_the_shops_on_the_way_not_the_nearest(db_session, planning_catalog, limit):
    # 起终点在西，景点在东。店 1 在正中间（离两头都远但完全顺路），店 2 在起点北边 6 公里多（绕路最多），店 3 在景点旁边。
    for place_id in ("start", "end"):
        place_at(planning_catalog, place_id, 34.79, 114.30)
    place_at(planning_catalog, "park", 34.79, 114.40)
    place_at(planning_catalog, "restaurant1", 34.79, 114.35)
    place_at(planning_catalog, "restaurant2", 34.85, 114.30)
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    planning_catalog.opening("restaurant3")
    place_at(planning_catalog, "restaurant3", 34.80, 114.40)
    planning_catalog.vendor("vendor3", "restaurant3")
    planning_catalog.add(content.FoodSupply, supply_id="supply:cake:vendor3", food_id="cake", vendor_id="vendor3",
                         evidence_note="synthetic supplier evidence")
    selections = [("place:park", "must"), ("food:cake", "must")]
    assert cake_vendors(prepared(db_session, selections)) == {"vendor1", "vendor2", "vendor3"}

    limit(2)
    snapshot = prepared(db_session, selections)
    assert cake_vendors(snapshot) == {"vendor1", "vendor3"}
    note = next(row for row in snapshot["assumptions"] if row["code"] == "basket_dish_vendors_pruned")
    assert (note["item_id"], note["available_vendors"], note["vendors"]) == ("food:cake", 3, 2)


def test_shops_closed_during_the_day_do_not_take_the_places(db_session, planning_catalog, limit):
    # 最顺路的两家（店 1、店 3）上午 11 点就关门，游客 12 点才出门：名额给当天去得了的店 2。
    for place_id in ("start", "end"):
        place_at(planning_catalog, place_id, 34.79, 114.30)
    place_at(planning_catalog, "park", 34.79, 114.40)
    place_at(planning_catalog, "restaurant1", 34.79, 114.35)
    place_at(planning_catalog, "restaurant2", 34.85, 114.30)
    planning_catalog.place("restaurant3", "restaurant", catalog=False)
    place_at(planning_catalog, "restaurant3", 34.80, 114.40)
    planning_catalog.session.delete(planning_catalog.session.get(content.OpeningRule, f"open:restaurant1:{DAY}"))
    planning_catalog.opening("restaurant1", "08:00", "11:00", identity="open:restaurant1:morning")
    planning_catalog.opening("restaurant3", "08:00", "11:00")
    planning_catalog.vendor("vendor3", "restaurant3")
    planning_catalog.add(content.FoodSupply, supply_id="supply:cake:vendor3", food_id="cake", vendor_id="vendor3",
                         evidence_note="synthetic supplier evidence")
    limit(1)
    doc = document(day_windows={"default": {"start": "12:00", "end": "18:00"}, "overrides": {}})
    snapshot = prepared(db_session, [("place:park", "must"), ("food:cake", "must")], doc)
    assert "vendor2" in cake_vendors(snapshot)
    assert snapshot["planner_input"] is not None


@pytest.mark.parametrize("field", ["budget", "walking_limit"])
def test_hard_limits_keep_every_shop(db_session, planning_catalog, limit, field):
    # 有硬预算或硬步行上限时不筛：最顺路的店可能都超预算或走得太远，唯一合规的那家不能先被筛掉。
    limit(1)
    doc = document(**{field: {"state": "value", "strength": "hard", "value": {**BUDGET, "categories": ["food"]}
                              if field == "budget" else {"max_km": 1.2}}})
    assert cake_vendors(prepared(db_session, [("place:park", "must"), ("food:cake", "must")], doc)) == {"vendor1", "vendor2"}


@pytest.mark.parametrize("booked", [True, False])
def test_replan_keeps_the_shop_a_dish_is_planned_at(planning_sessions, planning_catalog, limit, booked):
    # 已约好的、或只是原行程里排在这家店的（延长停留等操作都指向它），重排筛店时都保留。
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("food:cake", "must")], document(),
                          commitments=[("food:cake", DAY)] if booked else ())
    cake = next(row for row in candidate.day["activities"] if row["item_id"] == "food:cake")
    booked = cake["selected_vendor"]["vendor_id"]
    other = {"vendor1": "restaurant2", "vendor2": "restaurant1"}[booked]
    booked_place = {"vendor1": "restaurant1", "vendor2": "restaurant2"}[booked]
    # 重排时另一家店正好在路上、约好的那家变得最绕；只留一家时也必须留约好的那家。
    with planning_sessions.begin() as session:
        for place_id, lat, lon in (("start", 34.79, 114.30), ("end", 34.79, 114.30), ("park", 34.79, 114.30),
                                   (other, 34.79, 114.30), (booked_place, 34.95, 114.60)):
            row = session.get(content.Place, place_id)
            row.latitude, row.longitude, row.coordinate_system = lat, lon, "gcj02"
    limit(1)
    job = replan(planning_sessions, candidate.trip_id, anchor="09:00", location={"place_id": "start"})
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)["business_result"]
    kept = next(row for row in saved.day["activities"] if row["item_id"] == "food:cake")
    assert kept["selected_vendor"]["vendor_id"] == booked
