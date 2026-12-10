from math import degrees

import pytest

from bianliang.planner.contract import Activity, Location
from bianliang.planning.prepare import Preparation
from bianliang.planning.transfers import FixtureTransferProvider, transfer_modes
from tests.planning_helpers import DAY, document


def point(identity, meters):
    return Location(loc_id=identity, label=identity, place_id=None, lon=114.35,
                    lat=34.79 + degrees(meters / 6371008.8), coordinate_system="gcj02")


@pytest.mark.parametrize("meters,modes,expected", [
    (2999, ["walk", "taxi", "transit"], ["walk", "taxi", "transit"]),
    (3001, ["walk", "taxi", "transit"], ["taxi", "transit"]),
    (999, ["walk", "taxi", "transit"], ["walk", "taxi"]),
    (1001, ["walk", "taxi", "transit"], ["walk", "taxi", "transit"]),
    (4000, ["walk"], ["walk"]),
    (4000, ["walk", "drive"], ["drive"]),
    (800, ["walk", "transit"], ["walk"]),
    (800, ["transit"], ["transit"]),
])
def test_transfer_modes_use_distance_and_allowed_alternatives(meters, modes, expected):
    assert transfer_modes(point("first", 0), point("second", meters), modes) == expected


def test_missing_coordinate_keeps_all_modes():
    unknown = Location(loc_id="missing", label="Missing", place_id=None)
    modes = ["walk", "taxi", "transit"]
    assert transfer_modes(unknown, point("known", 0), modes) == modes


def activity(location, *, needs=(), kind="meal", identity=None, parent=None):
    return Activity(activity_id=identity or location, kind=kind, item_id=None, satisfies_items=[],
                    satisfies_meals=list(needs), loc_id=location, parent_activity_id=parent, earliest_start=540,
                    latest_end=1080, duration_min=30, origin="system" if kind == "meal" else "basket")


@pytest.mark.parametrize("extra_use", [None, "interest", "nested_visit", "dinner", "start", "end"])
def test_transfer_estimates_excludes_only_same_single_meal_pairs(extra_use):
    provider = FixtureTransferProvider(default_minutes=5)
    preparation = Preparation("mock", [], document(transport_modes=["taxi"]), [], DAY, {}, provider)
    preparation.locations = {identity: point(identity, 100 * index) for index, identity in
                             enumerate(("lunch_a", "lunch_b", "both", "dinner", "start", "end"))}
    preparation.activities = [activity("lunch_a", needs=["lunch"]), activity("lunch_b", needs=["lunch"]),
                              activity("both", needs=["lunch", "dinner"]), activity("dinner", needs=["dinner"])]
    if extra_use == "interest":
        preparation.activities.append(activity("lunch_a", kind="visit", identity="interest"))
    elif extra_use == "nested_visit":
        preparation.activities.append(activity("lunch_a", kind="visit", identity="nested", parent="park"))
    elif extra_use == "dinner":
        preparation.activities.append(activity("lunch_a", needs=["dinner"], identity="second_meal"))

    start = preparation.locations["lunch_a" if extra_use == "start" else "start"]
    end = preparation.locations["lunch_a" if extra_use == "end" else "end"]
    progress = []
    preparation.transfer_estimates(start, end, lambda done, total: progress.append((done, total)))

    calls = {(origin, destination) for origin, destination, _, _ in provider.calls}
    assert (("lunch_a", "lunch_b") in calls) == (extra_use not in (None, "end"))
    assert (("lunch_b", "lunch_a") in calls) == (extra_use not in (None, "start"))
    assert {("lunch_b", "both"), ("both", "lunch_b"), ("lunch_b", "dinner"), ("dinner", "lunch_b")} <= calls
    assert not preparation.gaps
    assert len(preparation.transfers) == len(calls)
    assert progress == [(done, len(calls)) for done in range(len(calls) + 1)]


@pytest.mark.parametrize("extra_use", [None, "vendor_item", "system_meal", "start", "end"])
def test_transfer_estimates_skip_pairs_that_only_offer_one_item(extra_use):
    """同一道菜的几家店最多只选一家，店与店之间不查路程；某家店还有别的用处时照查。"""
    provider = FixtureTransferProvider(default_minutes=5)
    preparation = Preparation("mock", [], document(transport_modes=["taxi"]), [], DAY, {}, provider)
    preparation.locations = {identity: point(identity, 100 * index) for index, identity in
                             enumerate(("shop_a", "shop_b", "park", "start", "end"))}

    def dish(location, identity, needs=()):
        return activity(location, kind="food", identity=identity, needs=needs).model_copy(
            update={"item_id": "food:x", "satisfies_items": ["food:x"]})

    preparation.activities = [dish("shop_a", "a_snack"), dish("shop_a", "a_lunch", ["lunch"]),
                              dish("shop_b", "b_snack"), activity("park", kind="visit", identity="park").model_copy(
                                  update={"item_id": "place:p", "satisfies_items": ["place:p"]})]
    if extra_use == "vendor_item":
        preparation.activities.append(activity("shop_a", kind="visit", identity="vendor").model_copy(
            update={"item_id": "vendor:a", "satisfies_items": ["vendor:a"]}))
    elif extra_use == "system_meal":
        preparation.activities.append(activity("shop_a", needs=["dinner"], identity="supper"))

    start = preparation.locations["shop_a" if extra_use == "start" else "start"]
    end = preparation.locations["shop_a" if extra_use == "end" else "end"]
    preparation.transfer_estimates(start, end)

    calls = {(origin, destination) for origin, destination, _, _ in provider.calls}
    shared = extra_use is None
    assert (("shop_a", "shop_b") in calls) == (not shared and extra_use != "end")
    assert (("shop_b", "shop_a") in calls) == (not shared and extra_use != "start")
    assert {("shop_b", "park"), ("park", "shop_b")} <= calls


def test_unqueried_shop_to_shop_leg_keeps_walking_preference():
    """同一道菜两家店之间的路段不查，也就不会因为它“步行米数未知”而关掉少走路（总纲第 2 节）。"""
    from bianliang.planner.solver import solve
    from bianliang.planning.transfers import Estimate
    from tests.test_planner import problem

    def leg(minutes, mode, walking=None):
        return Estimate(minutes, mode, {"kind": "fixture", **({"walking_m": walking} if walking is not None else {})})

    estimates = {("here", "shop_a"): leg(5, "walk", 1500), ("shop_a", "here"): leg(5, "walk", 1500),
                 ("here", "shop_b"): leg(10, "taxi"), ("shop_b", "here"): leg(10, "taxi"),
                 ("shop_a", "shop_b"): leg(15, "transit"), ("shop_b", "shop_a"): leg(15, "transit")}
    provider = FixtureTransferProvider(estimates)
    preparation = Preparation("mock", [], document(transport_modes=["walk", "taxi", "transit"]), [], DAY, {}, provider)
    preparation.locations = {identity: point(identity, meters) for identity, meters in
                             (("here", 0), ("shop_a", 300), ("shop_b", 600))}
    preparation.activities = [activity(shop, kind="food", identity=shop).model_copy(
        update={"item_id": "food:x", "satisfies_items": ["food:x"], "satisfies_meals": []}) for shop in ("shop_a", "shop_b")]
    preparation.transfer_estimates(preparation.locations["here"], preparation.locations["here"])
    assert {(row.from_loc, row.to_loc) for row in preparation.transfers} == {
        ("here", "shop_a"), ("shop_a", "here"), ("here", "shop_b"), ("shop_b", "here")}

    request = problem([row.model_dump(mode="json") | {"item_id": "food:x"} for row in preparation.activities],
                      transfers=[row.model_dump(mode="json") for row in preparation.transfers],
                      reduce_walking_dates=[DAY], walking_limit_m=1000)
    result = solve(request)
    assert [row.activity_id for row in result.schedule] == ["shop_b"]
