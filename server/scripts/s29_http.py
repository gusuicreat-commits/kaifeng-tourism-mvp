"""Run offline HTTP scenarios against a local server using the restored S29 copy."""

import argparse
import hashlib
import json
import os
from datetime import date, timedelta
from time import monotonic, sleep
from unittest.mock import patch
from uuid import UUID

import httpx
from sqlalchemy import text

from bianliang.db import SessionLocal
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.worker import Worker
from bianliang.planner.pattern_scoring import pattern_solution
from bianliang.planner.scoring import Stages
from bianliang.planning.handler import make_handler
from tools.baseline_scenarios import DistanceTransfers, GARDEN, NORTH_STATION, OVERNIGHT, SHOW, WALL, change, day_record


DATABASE = 'postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_s29'
EVENING = 'place:pl_wb_000013'
SCENES = ('balanced', 'more', 'dense', 'dense-small', 'three-lunch', 'relaxed', 'rest', 'timing', 'budget', 'conflict', 'missing', 'meals', 'night', 'show')


def historical_trip():
    with SessionLocal() as session:
        return session.execute(text('''SELECT s.fact_snapshot, s.requirement_document FROM itinerary_versions v
            JOIN planning_input_snapshots s USING(input_snapshot_id) WHERE itinerary_version_id=:version'''),
            {'version': '15a4aded-e235-41b5-a1a7-88027f398646'}).one()


def inputs(scene):
    days = 2 if scene == 'more' else 1
    first = date(2026, 11, 28)
    basket = [GARDEN, (WALL[0], 'want')]
    conditions = [change('pace', 'more' if scene == 'more' else 'relaxed' if scene == 'relaxed' else 'balanced')]
    budget = change('budget', state='unlimited')
    begin, end = '09:00', '21:30'
    origin, destination, lodging = NORTH_STATION, NORTH_STATION, OVERNIGHT
    if scene in ('dense', 'dense-small', 'three-lunch'):
        facts, doc = historical_trip()
        days = 3
        first = date.fromisoformat(facts['days'][0]['date'])
        basket = [(row['item_id'], row['priority']) for row in facts['entries']]
        if scene in ('dense-small', 'three-lunch'):
            basket = [(item, priority) for item, priority in basket if item not in ('food:food_wb_000003', 'place:liushaoqi')]
        if scene == 'three-lunch':
            conditions.append(change('meal_authorizations', {'meals': [{'meal': 'lunch', 'date': str(first + timedelta(days=offset))}
                                                                       for offset in range(days)], 'snack_substitutions': []}))
        origin, destination = (doc[key]['value'] for key in ('start_point', 'end_point'))
        lodging = facts['overnights'][0]['place']
    elif scene == 'rest':
        conditions.append(change('rest', {'needed': True, 'windows': [{'start': '13:00', 'end': '14:30', 'duration_min': 30}]}))
    elif scene == 'budget':
        budget = dict(change('budget', {'amount_minor': 200000, 'currency': 'CNY', 'per': 'group', 'period': 'trip', 'mode': 'total', 'categories': ['tickets']}), strength='hard')
    elif scene == 'conflict':
        basket = [GARDEN, WALL]
        begin, end = '10:00', '11:00'
        conditions.append(change('visit_durations', {item: {'minutes': 50} for item, _ in basket}))
    elif scene == 'missing':
        basket = [('program:prg_hist_kf_notice_left_17', 'must')]
    elif scene == 'meals':
        basket = [('food:food_wb_000001', 'must'), ('food:food_wb_000003', 'want')]
        conditions.append(change('meal_authorizations', {'meals': [{'date': str(first), 'meal': meal} for meal in ('lunch', 'dinner')], 'snack_substitutions': []}))
    elif scene == 'night':
        basket = [(EVENING, 'must')]
        begin, end = '18:00', '22:00'
    elif scene == 'show':
        basket = [GARDEN, SHOW]
        end = '22:00'
    conditions.extend([change('dates', {'start_date': str(first), 'end_date': str(first + timedelta(days=days-1))}),
        change('day_windows', {'default': {'start': begin, 'end': end}, 'overrides': {}}), change('start_point', origin),
        change('end_point', destination), change('party', {'size': 2, 'breakdown': {'adult': 2}}),
        change('transport_modes', ['taxi']), budget])
    return basket, conditions, [str(first + timedelta(days=index)) for index in range(days-1)], lodging


def exercise(client, scene, worker):
    def api(method, path, **body):
        response = client.request(method, path, json=body or None)
        if response.is_error:
            raise ValueError((method, path, response.status_code, response.text))
        return response.json()

    started = monotonic()
    trip = api('POST', 'trips', city='kaifeng')
    root = 'trips/' + trip['trip_id']
    basket, conditions, nights, lodging = inputs(scene)
    for index, (item, priority) in enumerate(basket):
        expression = {'timing': {'start': '10:00', 'end': '15:00'}} if scene == 'timing' and index == 0 else {}
        api('PUT', root + '/basket/items/' + item, expected_revision=index, priority=priority, expression=expression)
    api('POST', root + '/interests/confirm', expected_revision=len(basket))
    revised = api('PATCH', root + '/requirements', expected_revision=0, changes=conditions)
    assert not revised['rejected'], revised['rejected']
    for index, night in enumerate(nights):
        api('PUT', root + '/overnights/' + night, expected_lodging_revision=index, kind='custom_location', place=lodging,
            provenance={'channel': 'card'})
    job = api('POST', root + '/planning-jobs', kind='initial', idempotency_key='s29')['job']
    paths = []

    def trace(stages):
        paths.append('cp')
        result = pattern_solution(stages)
        if result is not None:
            paths[-1] = 'exact'
        return result

    with patch('bianliang.planner.scoring.pattern_solution', trace):
        assert worker.run_once(job_id=UUID(job['job_id']))
    job = api('GET', 'planning-jobs/' + job['job_id'])
    assert job['status'] == 'succeeded', job['error']
    ref = job['result_ref']
    stages = ref.get('stage_report', [])
    result = dict(scene=scene, path=paths[0] if paths else None, result=job['business_result'], solve=ref.get('solve_seconds'),
        stages=[(row['name'], row['status']) for row in stages], wall=any(row['wall_limit_reached'] for row in stages),
        confirmed=False, issues=None, digest=None, gaps=[row.get('reason') for row in ref['gaps']])
    if 'candidate_id' in ref:
        candidate = api('GET', 'candidates/' + ref['candidate_id'])
        result['issues'] = len(candidate['review']['issues'])
        days = list(map(day_record, candidate['days']))
        result['digest'] = hashlib.sha256(json.dumps(days, sort_keys=True).encode()).hexdigest()
        if candidate['confirmable']:
            version = api('POST', root + '/itinerary/confirm', candidate_id=ref['candidate_id'], idempotency_key='s29',
                expected_base_itinerary_version_id=None, expected_progress_version=0)['itinerary_version']
            assert version['version_no'] == 1
            result['confirmed'] = True
        activities = [row for day in days for row in day['activities']]
        result['scheduled'] = [(row['kind'], row['item_id'], row['start']) for row in activities]
    if 'conflict_report_id' in ref:
        conflict = api('GET', 'conflict-reports/' + ref['conflict_report_id'])
        result['conflict'] = conflict['constraints']
    if scene == 'conflict':
        assert result['result'] == 'proven_conflict' and any(key.startswith('must:') for key in result['conflict'])
    elif scene == 'missing':
        assert result['result'] == 'need_facts' and 'no_sessions_on_date' in result['gaps']
    elif result['result'] != 'not_found_yet':
        assert result['confirmed'] and result['issues'] == 0 and len(days) == len(nights) + 1
        if scene in ('rest', 'relaxed'):
            assert any(row['kind'] == 'rest' for row in activities)
        if scene == 'timing':
            assert any(row['item_id'] == GARDEN[0] and 600 <= row['start'] <= 900 for row in activities)
        if scene == 'meals':
            assert {meal['meal'] for meal in candidate['meals']} == {'lunch', 'dinner'}
        if scene == 'night':
            assert any(row['item_id'] == EVENING and row['start'] >= 1080 for row in activities)
        if scene == 'show':
            assert any(row['item_id'] == SHOW[0] and row['kind'] == 'session' for row in activities)
    result['seconds'] = round(monotonic() - started, 3)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--only', nargs='+', choices=SCENES, default=SCENES)
    parser.add_argument('--stall-after-incumbent', action='store_true', help='simulate descheduling until the real wall deadline')
    args = parser.parse_args()
    if os.environ.get('BL_DATABASE_URL') != DATABASE:
        parser.error('point BL_DATABASE_URL at the local bianliang_s29 copy')
    with SessionLocal() as session:
        provider = DistanceTransfers(session)
    handlers = HandlerRegistry()
    handlers.register('plan', make_handler(provider=provider))
    worker = Worker(SessionLocal, handlers=handlers)
    advance = Stages.advance

    def interrupt(stages, name, objective, **kwargs):
        if args.stall_after_incumbent and stages.best is not None and not stages.wall_stopped:
            sleep(max(0, stages.safety_deadline - monotonic()))
        return advance(stages, name, objective, **kwargs)

    with patch.object(Stages, 'advance', interrupt), httpx.Client(base_url='http://127.0.0.1:18293/api/v2/', headers={'X-BL-Owner': 's29-http'}, trust_env=False) as client:
        for scene in args.only:
            for run in range(args.runs):
                print(json.dumps(dict(run=run+1, **exercise(client, scene, worker)), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
