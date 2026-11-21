from datetime import date

import pytest
from ortools.sat.python import cp_model

from bianliang.planner.contract import MealNeed
from bianliang.planner.meals import covers_meal_window, meal_satisfied
from bianliang.planner.policy import LEGACY_POLICY_VERSION, POLICY_VERSION, PREVIOUS_POLICY_VERSION
from bianliang.planner.solver import Model
from tests.test_planner import activity, problem


LUNCH = MealNeed(need_id="lunch", date=date(2026, 11, 17), meal="lunch",
                 window_start=720, window_end=780, stay_min=45)


def meal_activity(identity, start, end, *, system=False):
    return activity(identity, end - start, kind="meal" if system else "food", item_id=None,
                    satisfies_items=[], satisfies_meals=[LUNCH.need_id],
                    origin="system" if system else "basket", fixed_start=start, fixed_end=end)


@pytest.mark.parametrize(("start", "end", "expected"), [
    (720, 780, True),
    (720, 765, True),
    (735, 780, True),
    (719, 764, False),
    (736, 781, False),
    (720, 764, False),
])
def test_meal_window_agrees_with_solver_cover(start, end, expected):
    model = Model(problem([meal_activity("meal-activity", start, end)], meal_needs=[LUNCH], participating_groups=[]))
    model.activities()
    model.cp.add(model.intervals["meal-activity"].present == 1)

    solver = cp_model.CpSolver()
    assert solver.solve(model.cp) == cp_model.OPTIMAL
    cover_name = f"covers:{LUNCH.need_id}:meal-activity"
    cover_index = next(index for index, variable in enumerate(model.cp.proto.variables) if variable.name == cover_name)
    cover = model.cp.get_bool_var_from_proto_index(cover_index)
    assert all(covers_meal_window(LUNCH, start, end)) == solver.boolean_value(cover) == expected


@pytest.mark.parametrize("policy", [POLICY_VERSION, PREVIOUS_POLICY_VERSION, LEGACY_POLICY_VERSION])
@pytest.mark.parametrize(("basket_count", "system_count", "current_satisfied", "earlier_satisfied"), [
    (0, 0, False, False),
    (0, 1, True, True),
    (0, 2, False, False),
    (1, 0, True, True),
    (1, 1, False, False),
    (1, 2, False, False),
    (2, 0, True, False),
    (2, 1, False, False),
    (2, 2, False, False),
])
def test_meal_satisfaction_agrees_with_solver(policy, basket_count, system_count, current_satisfied, earlier_satisfied):
    activities = [meal_activity(f"basket-{index}", 720, 765) for index in range(basket_count)]
    activities += [meal_activity(f"system-{index}", 720, 765, system=True) for index in range(system_count)]
    model = Model(problem(activities, meal_needs=[LUNCH], policy_version=policy, participating_groups=[]))
    model.activities()
    for interval in model.intervals.values():
        model.cp.add(interval.present == 1)

    current = policy == POLICY_VERSION
    satisfied = meal_satisfied(basket_count, system_count, current)
    assert satisfied == (current_satisfied if current else earlier_satisfied)

    solver = cp_model.CpSolver()
    feasible = satisfied or (current and basket_count == system_count == 0)
    assert solver.solve(model.cp) == (cp_model.OPTIMAL if feasible else cp_model.INFEASIBLE)
    if feasible and current:
        assert solver.boolean_value(model.meal_hits[LUNCH.need_id]) == satisfied
