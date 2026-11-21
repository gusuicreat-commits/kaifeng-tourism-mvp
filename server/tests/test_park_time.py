import pytest
from ortools.sat.python import cp_model

from bianliang.planner.contract import Activity, is_in_park_meal_row
from bianliang.planner.park_time import ParkTime, breakdown, reference_minutes, transition_minutes
from bianliang.planner.solver import Model
from bianliang.planning.costs import is_in_park_meal
from bianliang.planning.presentation import park_duration
from tests.test_planner import activity, problem


@pytest.mark.parametrize(("empty", "expected"), [(None, 45), (0, 45), (30, 45), (240, 240)])
def test_reference_minutes(empty, expected):
    assert reference_minutes(45, empty) == expected


@pytest.mark.parametrize(("project_count", "expected"), [(0, 0), (1, 0), (2, 15), (3, 30)])
def test_transition_minutes(project_count, expected):
    assert transition_minutes(project_count) == expected


def test_f17_park_time_breakdown():
    assert breakdown(680, 45, 240, [60, 60, 70]) == ParkTime(
        base=45, reference=240, free_tour=240, transition=30, wait=220,
    )


def test_park_duration_labels_meal_when_free_tour_equals_entry_time():
    park = {"activity_id": "park", "start": 540, "end": 690, "park_base_min": 45, "park_empty_min": 240}
    children = [
        {"kind": "session", "parent_activity_id": "park", "start": 585, "end": 615},
        {"kind": "meal", "parent_activity_id": "park", "start": 630, "end": 690},
    ]
    assert park_duration(park, children)["explanation"] == (
        "园区停留共 150 分钟：入园 45 分钟 + 节目 30 分钟 + 用餐 60 分钟 + "
        "移动 15 分钟（估计值，无路网依据）。"
    )


@pytest.mark.parametrize(("kind", "parent", "expected"), [
    ("meal", "park", True), ("meal", None, False), ("visit", "park", False), ("food", None, False),
])
def test_in_park_meal_contract(kind, parent, expected):
    row = activity("stop", kind=kind, parent_activity_id=parent,
                   origin="system", satisfies_meals=["lunch"] if kind == "meal" else [])
    assert is_in_park_meal_row(row) is expected
    assert Activity.model_validate(row).is_in_park_meal() is expected
    assert is_in_park_meal(row) is expected


def test_missing_parent_is_not_an_in_park_meal():
    row = activity("lunch", kind="meal", origin="system", satisfies_meals=["lunch"])
    assert is_in_park_meal_row(row) is False
    assert Activity.model_validate(row).is_in_park_meal() is False


@pytest.mark.parametrize(("start", "end", "project_slots", "meal_slots", "expected_wait"), [
    pytest.param(870, 1250, [("visit", 960, 30), ("session", 1180, 70)], [], 25, id="no-park-meal"),
    pytest.param(570, 1250, [("session", 1180, 70)], [("lunch", 720), ("dinner", 1080)], 220,
                 id="two-park-meals"),
    pytest.param(900, 1250, [("session", 1180, 70)], [], 40, id="sessions-only"),
    pytest.param(525, 645, [("session", 570, 30), ("session", 615, 30)], [], 0, id="span-plus-entry"),
])
def test_solver_idle_matches_park_time(start, end, project_slots, meal_slots, expected_wait):
    park = activity("park", 45, kind="park_visit", earliest_start=480, latest_end=1320, last_entry=start,
                    park_base_min=45, park_empty_min=240)
    projects = [activity(f"project-{index}", duration, kind=kind, parent_activity_id="park", latest_end=1320,
                         fixed_start=slot_start, fixed_end=slot_start + duration)
                for index, (kind, slot_start, duration) in enumerate(project_slots)]
    meals = [activity(name, 60, kind="meal", origin="system", item_id=None, satisfies_items=[],
                      satisfies_meals=[name], parent_activity_id="park", latest_end=1320,
                      fixed_start=slot_start, fixed_end=slot_start + 60, optional=False)
             for name, slot_start in meal_slots]
    needs = [{"need_id": name, "date": "2026-11-17", "meal": name,
              "window_start": slot_start, "window_end": slot_start + 60, "stay_min": 60}
             for name, slot_start in meal_slots]
    request = problem([park, *projects, *meals], meal_needs=needs)
    request.day.window_start = 480
    request.day.window_end = 1320
    model = Model(request)
    model.activities()
    parent = model.intervals["park"]
    model.cp.add(parent.start == start)
    model.cp.add(parent.end == end)
    solver = cp_model.CpSolver()

    assert solver.solve(model.cp) == cp_model.OPTIMAL
    selected_minutes = [solver.value(model.intervals[row["activity_id"]].size) for row in [*projects, *meals]
                        if solver.boolean_value(model.intervals[row["activity_id"]].present)]
    assert len(selected_minutes) == len(project_slots) + len(meal_slots)
    stay = breakdown(solver.value(parent.size), park["park_base_min"], park["park_empty_min"], selected_minutes)
    assert stay.wait == expected_wait
    assert solver.value(sum(model.idle_minutes)) == stay.wait
