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
