from dataclasses import replace

import pytest
from ortools.sat.python import cp_model

from bianliang.planner import scoring
from bianliang.planner.solver import solve
from tests.planning_helpers import DAY
from tests.test_planner import activity, problem
from tests.test_s19_scoring import fixed, leg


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
    monkeypatch.setattr(scoring, 'POLICY', replace(scoring.POLICY, sparse_work_per_second=1.44 / 19))
    result = solve(request)
    stages = {stage.name: (stage.status, stage.value) for stage in result.stage_report}
    assert stages['pace_cost'][0] == 'feasible'
    assert stages['meal_count'] == ('optimal', 2) and stages['unranked_count'] == ('optimal', 8)
    assert [stages[name] for name in ('heavy_meal_repeats', 'avoid_duplicate_meals', 'light_meal_repeats')] == [
        ('optimal', 0), ('optimal', 2), ('optimal', 0)]
    assert not any(stage.wall_limit_reached for stage in result.stage_report)
