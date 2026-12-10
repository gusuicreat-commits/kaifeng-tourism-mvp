from dataclasses import replace
from pathlib import Path
from time import monotonic

import pytest
from ortools.sat.python import cp_model

from bianliang.planner import scoring
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import build_model, solve
from tests.planning_helpers import DAY
from tests.test_meal_rankings import basket_dish, lunch_and_dinner, ranked_lunch
from tests.test_planner import activity, problem
from tests.test_s19_scoring import fixed, leg


def held_out_input(name):
    return PlannerInput.model_validate_json((Path(__file__).parent / 'fixtures' / 'p4b' / name).read_bytes())


def test_relaxed_ranked_four_fit_twice(unhurried_planner_clock):
    request = held_out_input('g022.json')
    first, second = solve(request), solve(request)
    wants = {row.item_id for row in request.interests if row.priority == 'want'}
    selected = {row.activity_id for row in first.schedule}
    assert len(wants) == 4
    assert wants <= {item for row in request.activities if row.activity_id in selected for item in row.satisfies_items}
    assert first.stop_reason == second.stop_reason == 'optimal'
    timing = {'solve_seconds': True, 'stage_report': {'__all__': {'seconds', 'budget_seconds'}}}
    assert first.model_dump(exclude=timing) == second.model_dump(exclude=timing)


def test_relaxed_omission_keeps_proven_25_minute_detour(unhurried_planner_clock):
    result = solve(held_out_input('g018.json'))
    assert result.interest_reasons['place:pl_wb_000015'] == {'reason': 'pace_cost_exceeded', 'delta_minutes': 25}


def test_unresolved_suffix_preserves_work_for_first_missing_rank(monkeypatch):
    visits = [activity(f'visit-{index:02}', 30 + index % 4 * 10, earliest_start=540 + index % 5 * 5,
                       latest_end=670 + index % 3 * 15) for index in range(12)]
    request = problem(visits, priorities={row['item_id']: 'want' for row in visits}, pace='more', default_rest=False)
    for index, item in enumerate(request.interests, 1):
        item.rank = index
    monkeypatch.setattr(scoring, 'POLICY', replace(scoring.POLICY, work_per_second=0.01))
    result = solve(request)
    ranks = [(stage.value, stage.status) for stage in result.stage_report if stage.name.startswith('rank:')]
    assert ranks[:2] == [(1, 'optimal'), (1, 'optimal')]
    monkeypatch.setattr(scoring.Stages, 'batch_ranked', lambda stages, interests: 0)
    assert decisions(result) == decisions(solve(request))


@pytest.mark.parametrize(('vendor', 'occupied', 'expected'), [
    ('basket-store', [], (2, 1, 0)),
    ('other', [{'vendor_id': 'other', 'dish_id': 'dinner'}], (1, 1, 0)),
    ('other', [{'vendor_id': 'other', 'dish_id': 'previous'}], (0, 1, 1)),
    ('other', [], (0, 1, 0)),
])
def test_replayed_assignment_matches_repeat_objectives(monkeypatch, vendor, occupied, expected):
    lunch = basket_dish('lunch', 'dumpling', 'basket-store', 'lunch', 660)
    dinner = {**ranked_lunch('dinner', 1), 'loc_id': 'here', 'satisfies_meals': ['dinner'],
              'earliest_start': 960, 'latest_end': 1020, 'dining': {'vendor_id': vendor, 'dish_id': 'dinner'}}
    request = lunch_and_dinner([lunch, dinner]).model_dump(mode='json')
    request['occupied_dining'] = occupied
    finish = scoring.Stages.finish
    observed = []

    def check_assignment(stages):
        complete = finish(stages)
        observed.append(stages.repeat_values(stages.best))
        return complete

    monkeypatch.setattr(scoring.Stages, 'finish', check_assignment)
    result = solve(PlannerInput.model_validate(request))
    scores = tuple(stage.value for stage in result.stage_report if stage.name in (
        'heavy_meal_repeats', 'avoid_duplicate_meals', 'light_meal_repeats'))
    assert result.stop_reason == 'optimal' and observed == [scores] == [expected]


@pytest.mark.parametrize('keeps_want', [True, False])
def test_leftover_meal_witness_requires_same_wants(keeps_want):
    lunch = {**ranked_lunch('lunch', 1), 'loc_id': 'here'}
    dinner = {**lunch, 'activity_id': 'dinner', 'satisfies_meals': ['dinner'], 'earliest_start': 960, 'latest_end': 1020}
    other = {**dinner, 'activity_id': 'alternate', 'dining': {'vendor_id': 'other', 'dish_id': 'another'}}
    request = lunch_and_dinner([activity('required', 30), activity('wanted', 30), lunch, dinner, other])
    next(row for row in request.interests if row.item_id == 'wanted').priority = 'want'
    model = build_model(request)
    stages = scoring.Stages(model, monotonic())

    def assignment(meal, wanted):
        trial = model.cp.clone()
        trial.add(stages.meals == 2)
        trial.add(model.selected['wanted'] == wanted)
        trial.add(model.intervals[meal].present == 1)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        assert solver.solve(trial) in scoring.SOLUTIONS
        return solver

    stages.best = incumbent = assignment('dinner', True)
    alternate = assignment('alternate', keeps_want)
    stages.repeat_witness = stages.fixed_outcomes(alternate), stages.repeat_values(alternate), alternate
    stages.work_left = 0
    count = stages.certify_repeat_bounds(list(stages.meal_objectives()))
    assert count == (3 if keeps_want else 0)
    assert stages.best is (alternate if keeps_want else incumbent)


def decisions(result):
    return ([(stage.name, stage.value, stage.status) for stage in result.stage_report if stage.name.startswith('rank:')],
            {slot.activity_id for slot in result.schedule}, result.interest_reasons)


@pytest.mark.parametrize('conflict', [False, True])
def test_binary_rank_prefix_matches_sequential_decisions(monkeypatch, conflict):
    later = 570 if conflict else 660
    visits = [fixed('first', 540, 660), fixed('second', later, later + 30), fixed('third', later + 30, later + 60)]
    request = problem(visits, priorities={row['item_id']: 'want' for row in visits}, pace='more')
    for index, item in enumerate(request.interests, 1):
        item.rank = index
    batched = solve(request)
    monkeypatch.setattr(scoring.Stages, 'batch_ranked', lambda stages, interests: False)
    sequential = solve(request)
    assert batched.stop_reason == sequential.stop_reason == 'optimal'
    assert decisions(batched) == decisions(sequential)
    assert decisions(batched)[1] == ({'first'} if conflict else {'first', 'second', 'third'})
    if conflict:
        assert all(batched.interest_reasons[item] == {'reason': 'displaced_by_higher_rank', 'related_items': ['first']}
                   for item in ('second', 'third'))


@pytest.mark.parametrize('pace', ['balanced', 'relaxed'])
def test_individual_pace_gates_match_explicit_two_sided_minima(monkeypatch, pace):
    request = problem([fixed('required', 540, 570), fixed('nearby', 570, 600), activity('detour', 30, loc_id='far')],
                      pace=pace, default_rest=False, priorities={'nearby': 'want', 'detour': 'want'},
                      transfers=[leg('here', 'far', 31), leg('far', 'here', 32)])
    result = solve(request)

    def compare_both(stages, interest, baseline):
        selected = stages.model.selected[interest.item_id]
        included, checked_in = stages.run(stages.cost, extra=[selected], hint=baseline)
        excluded, checked_out = stages.run(stages.cost, extra=[~selected], hint=baseline)
        assert checked_in == checked_out == cp_model.OPTIMAL
        difference = included.value(stages.cost) - excluded.value(stages.cost)
        if reason := scoring.pace_exclusion(stages.limit, difference):
            stages.reasons[interest.item_id] = reason
            return False, excluded, None
        return True, included, None

    monkeypatch.setattr(scoring.Stages, 'compare', compare_both)
    reference = solve(request)
    assert result.stop_reason == reference.stop_reason == 'optimal'
    assert decisions(result) == decisions(reference)
    assert result.interest_reasons == {'detour': {'reason': 'pace_cost_exceeded', 'delta_minutes': 65}}


def test_unproven_pace_leaves_work_for_all_three_repeat_layers(monkeypatch):
    locations = ['here', 'shop-0', 'shop-1', 'shop-2', 'shop-3']
    visits = [fixed('required', 540, 570)]
    interests = [f'visit-{index}' for index in range(8)]
    visits.extend(activity(item, 25, loc_id=locations[index % len(locations)]) for index, item in enumerate(interests))
    needs = []
    for meal, start in [('lunch', 660), ('dinner', 900)]:
        needs.append(dict(need_id=meal, date=DAY, meal=meal, window_start=start, window_end=start + 75, stay_min=30))
        for rank, shop in enumerate(locations[1:], 1):
            visits.append(activity(f'{meal}-{shop}', 30, kind='meal', origin='system', item_id=None, satisfies_items=[],
                                   satisfies_meals=[meal], loc_id=shop, earliest_start=start, latest_end=start + 75,
                                   dining={'vendor_id': shop, 'dish_id': shop}, meal_pick={'list': meal, 'rank': rank, 'dish': shop}))
    transfers = [leg(source, target, 3 + abs(left - right) * 4) for left, source in enumerate(locations)
                 for right, target in enumerate(locations) if source != target]
    request = problem(visits, priorities=dict.fromkeys(interests, 'want'), meal_needs=needs, transfers=transfers,
                      budget={'max_seconds': 19, 'workers': 1})
    monkeypatch.setattr(scoring, 'POLICY', replace(scoring.POLICY, work_per_second=1.44 / 19))
    result = solve(request)
    stages = {stage.name: (stage.status, stage.value) for stage in result.stage_report}
    assert stages['pace_cost'][0] == 'feasible'
    assert stages['meal_count'] == ('optimal', 2) and stages['unranked_count'] == ('optimal', 8)
    assert [stages[name] for name in ('heavy_meal_repeats', 'avoid_duplicate_meals', 'light_meal_repeats')] == [
        ('optimal', 0), ('optimal', 2), ('optimal', 0)]
    assert not any(stage.wall_limit_reached for stage in result.stage_report)


@pytest.mark.parametrize('threshold', [0, 10 ** 9])
def test_dense_and_sparse_trips_get_the_same_work(monkeypatch, threshold):
    # 总纲第 10 节：“稠密”只决定怎么搜，计算量大小行程一样，不在门槛处骤降；墙钟最多 25 秒。
    from bianliang.planner import solver
    monkeypatch.setattr(solver, 'POLICY', replace(solver.POLICY, dense_route_pairs=threshold))
    request = problem([activity('visit-a', 30), activity('visit-b', 30)], priorities={'visit-a': 'want', 'visit-b': 'want'},
                      budget={'max_seconds': 60, 'workers': 1})
    model = build_model(request)
    assert model.dense == (threshold == 0)
    started = monotonic()
    stages = scoring.Stages(model, started)
    assert stages.work_left == pytest.approx(8)
    assert stages.deadline == pytest.approx(started + 25)
