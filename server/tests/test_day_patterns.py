from datetime import date
from time import monotonic

import pytest
from ortools.sat.python import cp_model

from bianliang.planner.contract import CostOption, CostRules, InterestTiming
from bianliang.planner.day_patterns import day_table, join_days, prepare_day
from bianliang.planner.meals import daily_vendor_groups, heavy_meal_terms
from bianliang.planner.pattern_scoring import pattern_solution
from bianliang.planner.scoring import Stages, conjunction
from bianliang.planner.solver import Model, solve
from tests.test_planner import activity, problem


def meal_problem(two_days=False):
    days = [problem().day.model_dump()]
    if two_days:
        days.append(dict(days[0], date=date(2026, 11, 18)))
    activities, meals, transfers = [], [], []
    for index, day in enumerate(days):
        day.update(window_start=540, window_end=880)
        for slot, begin, length in [('lunch', 610, 45), ('dinner', 710, 100)]:
            identity = f'{index}:{slot}'
            meals.append(dict(need_id=identity, meal=slot, date=day['date'], window_start=begin,
                              window_end=begin + length, stay_min=30))
            for item, vendor, location, fee in [('a', 'red', 'away', 90), ('b', 'red', 'here', 10),
                                                 ('c', 'blue', 'here', 80), ('d', 'green', 'away', 15)]:
                activities.append(activity(f'{identity}:{item}', 30, kind='food', date=day['date'], item_id=item,
                    satisfies_items=[item], satisfies_meals=[identity], earliest_start=begin, latest_end=begin + length,
                    loc_id=location, dining={'vendor_id': vendor}, cost={'known': True, 'amount_minor': fee}))
            activities.append(activity(identity + ':system', 30, kind='meal', origin='system', item_id=None,
                satisfies_items=[], satisfies_meals=[identity], date=day['date'], loc_id='here'))
        activities.append(activity(f'{index}:snack', 35, date=day['date'], item_id='a', satisfies_items=['a'],
                                   earliest_start=555, latest_end=850, loc_id='here'))
        transfers.extend(dict(from_loc=source, to_loc=target, date=day['date'], mode='taxi', minutes=minutes,
                              known_cost_minor=fee, source_ref={}) for source, target, minutes, fee in
                         [('here', 'away', 12 + index, 30), ('away', 'here', 7 + index, 20)])
    return problem(activities, days=days, day=days[0], meal_needs=meals, transfers=transfers,
                   priorities={'b': 'want', 'c': 'want', 'd': 'want'}, budget={'max_seconds': 10, 'workers': 1})


def stages_for(request):
    model = Model(request)
    model.activities()
    model.route()
    return Stages(model, monotonic())


@pytest.mark.parametrize('final', [False, True])
def test_every_flat_subset_matches_unrestricted_cp_optimum(final):
    request = meal_problem()
    stages = stages_for(request)
    model = stages.model
    bits = {row.item_id: 1 << index for index, row in enumerate(request.interests)}
    all_items = sum(bits.values())
    table = day_table(prepare_day(request, request.day, bits), monotonic() + 10, required=all_items if final else None)
    model.cp.add(stages.meals == 2)
    if final:
        model.cp.add(sum(stages.supplements) == 0)
        model.cp.add(sum(heavy_meal_terms(model, daily_vendor_groups(model), conjunction).values()) == 0)
    for mask in range(all_items + 1):
        trial = model.cp.clone()
        trial.clear_assumptions()
        for identity, bit in bits.items():
            alternatives = [model.intervals[row.activity_id].present for row in request.activities if identity in row.satisfies_items]
            trial.add(sum(alternatives) == int(bool(mask & bit)))
        trial.minimize(stages.cost)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        status = solver.solve(trial)
        if status == cp_model.INFEASIBLE:
            assert mask not in table
            continue
        assert status == cp_model.OPTIMAL and solver.value(stages.cost) == table[mask][0]
        if final:
            trial.add(stages.cost == table[mask][0])
            trial.minimize(model.cost)
            assert solver.solve(trial) == cp_model.OPTIMAL and solver.value(model.cost) == table[mask][1]


def test_disjoint_day_join_and_saturated_meal_reduction_match_full_stages():
    request = meal_problem(two_days=True)
    request.interests[1].rank = 1
    expected = solve(request)
    assert expected.stop_reason == 'optimal'
    stages = stages_for(request)
    stages.model.dense = True
    actual = pattern_solution(stages)
    assert actual is not None
    assert [(row.name, row.value, row.status) for row in actual[-1]] == [
        (row.name, row.value, row.status) for row in expected.stage_report]
    assert all(row.value == row.best_bound for row in actual[-1])
    bits = {row.item_id: 1 << index for index, row in enumerate(request.interests)}
    days = [prepare_day(request, day, bits) for day in request.days]
    mask = sum(bits.values())
    def joined(spare):
        return join_days([day_table(day, monotonic() + 10, required=mask, meal_items=mask, spare=spare)
                          for day in days])[mask][:2]
    assert joined(None) == joined(0)


def test_projection_defers_tickets_preferences_and_overlapping_meals():
    request = meal_problem()
    bits = {row.item_id: 1 << index for index, row in enumerate(request.interests)}
    request.cost_rules = CostRules(activity_options={row.activity_id: [CostOption(ticket='pass', known_minor=50)]
                                                   for row in request.activities})
    assert prepare_day(request, request.day, bits) is None
    request.cost_rules = None
    request.meal_needs[0].window_end = request.meal_needs[1].window_start + 1
    assert prepare_day(request, request.day, bits) is None
    request = meal_problem()
    request.interests[0].timing = InterestTiming(start=750)
    stages = stages_for(request)
    stages.model.dense = True
    assert pattern_solution(stages) is None
