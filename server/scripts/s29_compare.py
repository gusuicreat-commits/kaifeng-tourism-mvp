"""Seeded differential checks through the planner entry point, without a database."""

import argparse
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from random import Random
from unittest.mock import patch

from bianliang.content.opening import REGULAR_KIND, effective_opening_rules
from bianliang.planner import scoring
from bianliang.planner.contract import PlannerInput
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import solve
from bianliang.planning.availability import opening_window
from bianliang.planning.facts import Facts


SEED = 290028
FIRST = date(2026, 11, 25)
CONTROLS = ('relaxed', 'rest', 'free', 'timing', 'budget', 'walk', 'interests', 'activities', 'three-meals',
            'skip-meals', 'short-basket', 'session', 'split', 'overnight', 'threshold', 'unreachable', 'closed')
OVERLAPS = ((1, 'basket', 1), (1, 'basket', 2), (2, 'system', 1), (2, 'system', 2),
            (2, 'basket', 1), (2, 'basket', 2), (1, 'system', 1), (1, 'system', 2))


def overlap_case(index):
    count, origin, capacity = OVERLAPS[index]
    point = dict(loc_id='base', label='Base', place_id=None)
    days, needs, activities, interests = [], [], [], []
    for offset in range(count):
        day = FIRST + timedelta(days=offset)
        days.append(dict(date=day, start=point, end=point, window_start=720, window_end=900))
        slots = [f'meal:{day}:{name}' for name in ('lunch', 'dinner')]
        for number, name in enumerate(('lunch', 'dinner')):
            start = 720 + 60 * number
            needs.append(dict(need_id=slots[number], date=day, meal=name, window_start=start,
                              window_end=start + 120, stay_min=60))
            identity = f'{day}:{origin}:{number}'
            basket = origin == 'basket'
            if basket:
                interests.append(dict(item_id=identity, item_type='vendor', group='eat', priority='want'))
            first = 720 if capacity == 2 and number == 0 else 780
            activities.append(dict(activity_id=identity, date=day, item_id=identity if basket else None,
                satisfies_items=[identity] if basket else [], satisfies_meals=slots if basket else [slots[number]],
                origin=origin, kind='food' if basket else 'meal', loc_id='base', earliest_start=first,
                latest_end=first + 60, duration_min=60, dining=dict(vendor_id='shared')))
    first = activities[0]
    activities.extend({**first, 'activity_id': f'closed:{number}', 'earliest_start': 0, 'latest_end': 60}
                      for number in range(62))
    return PlannerInput.model_validate(dict(input_snapshot_id=f'overlap:{index}', policy_version=POLICY.policy_version,
        budget=dict(workers=1, max_seconds=POLICY.max_seconds), day=days[0], days=days, interests=interests, activities=activities,
        meal_needs=needs, transfers=[], participating_groups=['eat'] if interests else [], pace='more'))


def service_windows(day, overnight):
    common = dict(place_id='shop', valid_from=str(FIRST), weekdays=list(range(1, 8)))
    rows = [dict(common, regular_rule_id='lunch', segment=1, opens_time='11:00', closes_time='12:00'),
            dict(common, regular_rule_id='dinner', segment=2, opens_time='18:00',
                 closes_time='02:00' if overnight else '20:00', closes_next_day=overnight)]
    facts = Facts({'source': {'fixture': {}}, 'evidence': {row['regular_rule_id']: dict(source_id='fixture',
        object_type=REGULAR_KIND, object_id=row['regular_rule_id']) for row in rows}})
    return [opening_window(facts, rule, day) for rule in effective_opening_rules('shop', day, [], rows)]


def make_case(index, control=None):
    rng = Random(SEED + index)
    day_count = 2 if control in ('free', 'skip-meals') else 1 if control else 1 + index % 3
    size = 11 if control == 'interests' else 4 if control else 2 + index // 3 % 9
    days = [FIRST + timedelta(days=offset) for offset in range(day_count)]
    point = dict(loc_id='base', label='Base', place_id=None)
    daily = [dict(date=day, start=point, end=point, window_start=420, window_end=1440) for day in days]
    needs, activities, transfers = [], [], []
    for offset, day in enumerate(days):
        slots = ['lunch']
        if control in ('short-basket', 'split', 'overnight', 'three-meals') or (not control and index % 5 in (1, 3) and size >= 2 * day_count):
            slots.append('dinner')
        if control == 'three-meals':
            slots.insert(0, 'breakfast')
        if control in ('skip-meals', 'free') and offset == 0:
            slots = []
        for slot in slots:
            start = {'breakfast': 450, 'lunch': 660, 'dinner': 1080}[slot]
            identity = f'{day}:{slot}'
            needs.append(dict(need_id=identity, date=day, meal=slot, window_start=start, window_end=start+45, stay_min=30))
            activities.append(dict(activity_id=identity, kind='meal', origin='system', item_id=None, satisfies_items=[],
                date=day, loc_id='base', satisfies_meals=[identity], earliest_start=start, latest_end=start+45, duration_min=30,
                meal_pick=dict(list='test', rank=2, dish='stew'), dining=dict(vendor_id='default', dish_id='stew')))
        minutes = 85 if control == 'threshold' else rng.randrange(3, 18)
        for source, target in [('base', 'east'), ('east', 'base')]:
            transfers.append(dict(date=day, from_loc=source, to_loc=target, mode='walk', minutes=minutes,
                                  walking_m=800, known_cost_minor=rng.randrange(10), source_ref={}))

    food_count = min(size, max(1, len(needs) + int(index % 7 == 0)))
    if control in ('short-basket', 'threshold', 'closed', 'unreachable', 'session', 'walk', 'budget', 'free'):
        food_count = 1
    interests = []
    rank_mode = index // 2 % 3
    for number in range(size):
        identity = f'item-{number}'
        edible = number < food_count
        priority = 'want' if number else 'must'
        if not control and number >= len(needs) and number > 1:
            priority = rng.choice(['want', 'want', 'backup', 'must'])
        item_type = ('vendor' if number % 3 == 1 else 'food') if edible else 'place'
        rank = number+1 if rank_mode == 0 or (rank_mode == 2 and number % 2) else None
        interests.append(dict(item_id=identity, item_type=item_type, group='eat' if edible else 'play', priority=priority, rank=rank))
        base = dict(item_id=identity, satisfies_items=[identity], origin='basket', kind='food' if edible else 'visit',
                    duration_min=30 if edible else rng.randrange(12, 36), cost=dict(known=True, amount_minor=rng.randrange(1, 50)))
        if edible and needs:
            choices = [needs[number % len(needs)]]
            if not control and len(needs) > 1 and number % 2 == 0:
                choices.append(needs[(number+1) % len(needs)])
            for need in choices:
                for shop in range(1 if item_type == 'vendor' else 2):
                    dining = dict(vendor_id=f'vendor-{number % 3 + shop}')
                    if item_type == 'food':
                        dining['dish_id'] = f'dish-{number}'
                    activities.append(dict(base, date=need['date'], activity_id=f"{identity}:{need['need_id']}:{shop}",
                        loc_id='east' if shop else 'base', earliest_start=need['window_start'], latest_end=need['window_end'],
                        satisfies_meals=[need['need_id']], dining=dining))
            continue
        day = days[number % len(days)]
        start = 425 + number * 38 if not control else 700 + number * 45
        location = 'east' if number % 2 else 'base'
        windows = [(start, start + rng.randrange(60, 105), None)]
        if control == 'threshold':
            location = 'east' if number == size-1 else 'base'
            windows = [(690, 1000, None)]
        if control in ('split', 'overnight'):
            windows = service_windows(day, control == 'overnight')
        if number == size-1 and control == 'closed':
            windows = [(120, 190, None)]
        if number == size-1 and control == 'unreachable':
            location = 'island'
        for segment, (start, end, last) in enumerate(windows):
            row = dict(base, date=day, activity_id=f'{identity}:{segment}', loc_id=location, earliest_start=start,
                       latest_end=end, last_entry=last)
            if control == 'session' and number >= 2:
                row.update(kind='session', fixed_start=840, fixed_end=840+base['duration_min'], earliest_start=840, latest_end=900)
            activities.append(row)

    # Exercise the production density threshold with both open merchant options and out-of-window alternatives.
    first_day_count = sum(row['date'] == FIRST for row in activities)
    padding = 401 - len(activities) if control == 'activities' else max(0, 64-first_day_count)
    for number in range(padding):
        if not control and index % 6 == 1:
            meal = needs[0]
            activities.append(dict(activity_id=f'merchant-{number}', date=FIRST, kind='food', item_id='item-0',
                satisfies_items=['item-0'], satisfies_meals=[meal['need_id']], origin='basket',
                loc_id='base' if number % 3 else 'east', earliest_start=meal['window_start'] + number % 10,
                latest_end=meal['window_end'], duration_min=30, cost=dict(known=True, amount_minor=rng.randrange(1, 90)),
                dining=dict(vendor_id=f'shop-{number}', dish_id='dish-0')))
            continue
        activities.append(dict(activity_id=f'closed-{number}', date=FIRST, kind='visit', item_id='item-0',
            satisfies_items=['item-0'], origin='basket', loc_id='base', earliest_start=0, latest_end=90, duration_min=30))
    groups = sorted({row['group'] for row in interests})
    data = dict(input_snapshot_id=f's29-{index}-{control}', interest_snapshot_id='basket', policy_version=POLICY.policy_version,
        budget=dict(workers=1, max_seconds=POLICY.max_seconds), day=daily[0], days=daily, interests=interests, activities=activities,
        transfers=transfers, meal_needs=needs, participating_groups=groups, play_eat_focus=('play','eat','balanced')[index//5 % 3],
        is_replan=index % 4 == 0 or control in ('free', 'walk', 'budget', 'threshold'), pace='balanced' if index % 2 or control else 'more')
    if not control and index % 5 == 2:
        data['coverage_exceptions'] = [dict(exception_id='test', interest_snapshot_id='basket', group=groups[-1], status='active')]
    if control == 'relaxed':
        data['pace'] = 'relaxed'
    if control == 'rest':
        data['rests'] = [dict(rest_id='pause', date=FIRST, window_start=780, window_end=900, duration_min=30)]
    if control == 'free':
        data['free_days'] = [days[0]]
    if control == 'timing':
        interests[-1]['timing'] = dict(start=780, end=960)
    if control == 'budget':
        data['cost_rules'] = dict(remaining_minor=3, activity_options={row['activity_id']: [dict(known_minor=2)] for row in activities})
    if control == 'walk':
        data.update(walking_hard=True, walking_limit_m=100)
    return PlannerInput.model_validate(data)


class ReferenceStages(scoring.Stages):
    def __init__(self, model, started):
        super().__init__(model, started)
        self.deadline = self.safety_deadline = self.stage_deadline = started + 120
        self.stage_work = self.work_left = 10000
        self.neighborhood = []


def compare_input(request):
    exact = False

    def observe(stages):
        nonlocal exact
        result = original(stages)
        exact = result is not None
        return result

    original = scoring.pattern_solution
    with patch.object(scoring, 'pattern_solution', observe):
        actual = solve(request)
    with patch.object(scoring, 'pattern_solution', return_value=None), patch.object(scoring, 'Stages', ReferenceStages):
        reference = solve(request)

    def projection(result):
        return (result.status, [(stage.name, stage.value, stage.status) for stage in result.stage_report],
                result.interest_reasons, result.meal_reasons)

    if reference.status == 'proven_conflict':
        assert not exact and actual.status == reference.status and actual.conflict, request.input_snapshot_id
    else:
        assert reference.stop_reason == actual.stop_reason == 'optimal', (request.input_snapshot_id, actual.stop_reason, reference.stop_reason)
    assert projection(actual) == projection(reference), (request.input_snapshot_id, projection(actual), projection(reference))
    return exact, actual, reference


def compare_case(index, control=None):
    if control == 'required':
        if index == 3:
            from scripts.s32_cases import meal_alt_snapshot

            request = PlannerInput.model_validate(meal_alt_snapshot(3)['planner_input'])
        else:
            request = overlap_case(4) if index == 2 else make_case((1, 13)[index])
            request.meal_needs[-1].required = True
        exact, actual, reference = compare_input(request)
        assert not exact
        for result in (actual, reference):
            need = request.meal_needs[-1].need_id
            if index == 3:
                assert result.status == 'proven_conflict' and f'meal:{need}' in result.conflict.constraints
            else:
                assert any(slot.meal_need_id == need for slot in result.schedule)
        return dict(index=index, control=control, exact=exact, status=actual.status)
    if control == 'overlap':
        request = overlap_case(index)
        exact, actual, reference = compare_input(request)
        days, origin, capacity = OVERLAPS[index]
        assert not exact
        for result in (actual, reference):
            scores = {stage.name: stage.value for stage in result.stage_report}
            assert scores['meal_count'] == days * capacity
            assert scores['heavy_meal_repeats'] == (2 * days if capacity == 2 else 0)
            for day in request.days:
                slots = [row.meal_need_id for row in result.schedule if row.date == day.date]
                assert None not in slots and len(set(slots)) == len(slots) == capacity
        return dict(index=index, control=control, exact=exact, days=days, origin=origin, meals=scores['meal_count'])
    request = make_case(index, control)
    exact, actual, reference = compare_input(request)
    chosen = {row.activity_id for row in actual.schedule or []}
    if control in CONTROLS[:12]:
        assert not exact, control
    if control == 'relaxed' or control == 'rest':
        assert any(row.activity_id.startswith(('pause', 'rest:')) for row in actual.schedule)
    if control == 'free':
        assert not any(row.date == FIRST for row in actual.schedule if not row.activity_id.startswith('rest:'))
    if control == 'budget':
        assert len(chosen) == 1
    if control == 'walk':
        assert all(row.loc_id == 'base' for row in request.activities if row.activity_id in chosen)
    if control in ('closed', 'unreachable'):
        assert actual.interest_reasons['item-3']['reason'] == 'no_feasible_time'
    if control == 'threshold':
        assert exact and actual.interest_reasons['item-3']['reason'] == 'pace_cost_exceeded'
    return dict(index=index, control=control, exact=exact, status=actual.status, tied=actual.schedule != reference.schedule,
                days=len(request.days), interests=len(request.interests), pace=request.pace, focus=request.play_eat_focus,
                priorities=sorted({row.priority for row in request.interests}), ranked=sum(row.rank is not None for row in request.interests),
                replan=request.is_replan, exceptions=bool(request.coverage_exceptions), meals=len(request.meal_needs),
                food=sum(row.group=='eat' for row in request.interests), reasons=actual.interest_reasons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=324)
    parser.add_argument('--input', type=Path, help='compare a saved PlannerInput JSON')
    args = parser.parse_args()
    if args.input:
        exact, actual, reference = compare_input(PlannerInput.model_validate_json(args.input.read_bytes()))
        print(json.dumps(dict(exact=exact, tied=actual.schedule != reference.schedule,
                              actual=actual.model_dump(mode='json'), reference=reference.model_dump(mode='json'))))
        return 0
    totals = Counter(inconsistent=0)
    for index, control in [*((number, None) for number in range(args.count)), *enumerate(CONTROLS, 1000),
                           *((number, 'overlap') for number in range(len(OVERLAPS))),
                           *((number, 'required') for number in range(4))]:
        try:
            row = compare_case(index, control)
        except AssertionError as error:
            row = dict(index=index, control=control, error=str(error))
            totals['inconsistent'] += 1
        totals['total'] += 1
        totals['exact'] += int(row.get('exact', False))
        print(json.dumps(row, ensure_ascii=False), flush=True)
    print(json.dumps(dict(totals)))
    return int(bool(totals['inconsistent']))


if __name__ == '__main__':
    raise SystemExit(main())
