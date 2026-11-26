import argparse
from collections import Counter
from datetime import date, timedelta
import gzip
from hashlib import sha256
from itertools import pairwise
import json
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.content.opening import opening_identity
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.availability import available_supply, opening_window, session_window
from bianliang.planning.costs import candidate_costs, price, ticket_candidates, ticket_coverage
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from bianliang.planning.service import interest_outcomes
from bianliang.planning.transfers import FixtureTransferProvider
from tests.planning_helpers import document, entries


ROOT = Path(__file__).resolve().parent
PLACE_IDS = ('qifeng', 'yuefeimiao', 'pl_wb_000012', 'yunuo', 'yudian')
FOOD_IDS = ('food_wb_000017', 'food_hongshuni')
VENDOR_IDS = ('ven_wb_000020', 'ven_wb_000005')
DATES = (date(2026, 11, 28), date(2026, 12, 4), date(2026, 12, 20))


def read_bundle():
    records = [record for kind in ('source', 'price_rule', 'food_supply')
               for record in parse_file((ROOT / f'{kind}.json').read_bytes(), kind)]
    manifest = json.loads((ROOT / 'raw/manifest.json').read_text())['records']
    archived = set()
    sources = {}
    for item in manifest:
        if not item.get('path'):
            assert item['failure_kind'], item
            continue
        path = ROOT / item['path']
        contents = path.read_bytes()
        body = gzip.decompress(contents) if path.suffix == '.gz' else contents
        assert sha256(contents).hexdigest() == item['file_sha256'], path
        assert sha256(body).hexdigest() == item['sha256'], path
        archived.add(path)
        if item.get('source_id'):
            assert not item.get('failure_kind'), item
            assert item['anchor'] in body.decode('utf-8'), item['key']
            sources[item['source_id']] = item
    assert archived == set((ROOT / 'raw').iterdir()) - {ROOT / 'raw/manifest.json'}
    for kind, row in records:
        assert row['validation_status'] == 'unverified'
        if kind == 'source':
            entry = sources[row['source_id']]
            assert entry['url'] == row['url'] and entry['collected_at'] == row['collected_at']
            assert entry['sha256'] in row['locator']
        else:
            assert row['source_ids'] and set(row['source_ids']) <= sources.keys()
    return records, len(archived)


def import_bundle(session, records, replay):
    change_set = create_change_set(session, records, title='D25 游客资料收尾' + ('复导' if replay else ''),
                                   source_note='D25 证据原文与 SHA-256 见 raw/manifest.json')
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    result = {'id': str(change_set.change_set_id), 'validation_status': change_set.status,
              'records': dict(Counter(kind for kind, _ in records))}
    for level in ('errors', 'warnings'):
        result[level] = [{'object_type': row.object_type, 'object_id': row.object_id, **issue}
                         for row in changes for issue in row.validation[level]]
    if not replay and result['errors']:
        return result
    try:
        published, _ = publish(session, change_set.change_set_id)
    except MaintenanceError as error:
        if not replay or error.status_code != 409 or error.body.get('detail') != 'change_set_not_validated':
            raise
        result['publish_refused'] = {'status_code': error.status_code, **error.body}
    else:
        assert not replay, '复导不应成功'
        result.update(status=published.status, published_at=published.published_at.isoformat())
    return result


def windows(facts, place_id, day):
    return [(row, window) for row in facts.opening(place_id, day) if (window := opening_window(facts, row, day))]


def read_date(facts, day):
    party = {'size': 1}
    coverage = ticket_coverage(facts)
    places = {place_id: [{'window_min': window, **opening_identity(row),
                         'known_ticket_options': [choice.price for choice in ticket_candidates(
                             facts, {'place_id': place_id, **opening_identity(row)}, day, party, set(),
                             coverage=coverage, prices={}) if choice.price and choice.price['known']]}
                         for row, window in windows(facts, place_id, day)] for place_id in PLACE_IDS}
    vendors = {identity: {'windows_min': [window for _, window in windows(
        facts, facts.get('vendor', identity)['place_id'], day)],
        'meal_cost': price(facts, 'vendor', identity, day, party)} for identity in VENDOR_IDS}
    supplies = {food_id: [{'supply_id': row['supply_id'], 'vendor_id': row['vendor_id']}
                          for row in facts.find('supply', food_id=food_id) if available_supply(facts, row, day)]
                for food_id in FOOD_IDS}
    sessions = [{'id': row['session_id'], 'window_min': window}
                for row in facts.find('session', program_id='prg_wb_000009', business_date=day.isoformat())
                if (window := session_window(facts, row, day))]
    return {'places': places, 'vendors': vendors, 'supplies': supplies, 'sessions': sessions}


def read_state(session):
    session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
    facts = Facts(load_facts(session))
    overlaps = []
    for offset in range(31):
        day = date(2026, 11, 27) + timedelta(days=offset)
        for place_id in facts.rows['place']:
            spans = sorted(window for _, window in windows(facts, place_id, day))
            overlaps.extend({'date': str(day), 'place_id': place_id, 'windows': [left, right]}
                            for left, right in pairwise(spans) if left[1] > right[0])
    return {'dates': {str(day): read_date(facts, day) for day in DATES},
            'overlapping_opening_segments': len(overlaps), 'overlaps': overlaps}


def verify_plan(session):
    session.execute(text('SET TRANSACTION READ ONLY'))
    day = DATES[1]
    scenic = 'place:pl_wb_000012'
    dish = 'food:food_hongshuni'
    doc = document(dates={'start_date': str(day), 'end_date': str(day)},
                   party={'size': 1, 'breakdown': {'adult': 1}},
                   day_windows={'default': {'start': '10:00', 'end': '15:00'}, 'overrides': {}},
                   start_point={'place_id': 'pl_wb_000012', 'label': '延庆观', 'coordinate_system': 'unknown'},
                   end_point={'place_id': 'pl_wb_vendor_000005', 'label': '中兴楼', 'coordinate_system': 'unknown'},
                   visit_durations={scenic: {'minutes': 60}, dish: {'minutes': 45}},
                   meal_authorizations={'meals': [{'date': str(day), 'meal': 'lunch', 'stay_min': 45,
                                                  'window': {'start': '11:30', 'end': '13:30'}}],
                                        'snack_substitutions': []})
    snapshot = prepare('d25-plan', entries(session, [(scenic, 'must'), (dish, 'must')]),
                       doc, ['play', 'eat'], day, load_facts(session), FixtureTransferProvider(default_minutes=12))
    assert snapshot['business_result'] is None, snapshot['gaps']
    result = solve(PlannerInput.model_validate(snapshot['planner_input']))
    assert result.status == 'feasible', result
    checked = review(snapshot, result.schedule)
    assert checked['confirmable'], checked
    outcomes = interest_outcomes(snapshot, result)
    assert {row['item_id'] for row in outcomes if row['status'] == 'scheduled'} == {scenic, dish}, outcomes
    costs = candidate_costs(snapshot, candidate_days(snapshot, result.schedule))
    schedule = [{'activity_id': row.activity_id, 'start': row.start, 'end': row.end,
                 'detail': snapshot['activity_details'][row.activity_id]}
                for row in result.schedule if row.activity_id in snapshot['activity_details']]
    assert 'supp_d25_zhongxing_hongshuni' in {row['detail'].get('supply_id') for row in schedule}, schedule
    assert {3000, 8500} <= {row['amount_minor'] for row in costs['items'] if row.get('known')}, costs
    return {'status': result.status, 'review': checked, 'outcomes': outcomes, 'schedule': schedule,
            'costs': costs, 'transport': 'FixtureTransferProvider, 12 minutes per transfer'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('database', choices=['bianliang_d25'])
    parser.add_argument('mode', choices=['publish', 'inspect', 'replay'])
    args = parser.parse_args()
    engine = create_engine(f'postgresql+psycopg://bianliang@127.0.0.1:5433/{args.database}')
    records, count = read_bundle()
    output = {'archive_files_checked': count}
    if args.mode in ('publish', 'replay'):
        with Session(engine) as session:
            output['publication'] = import_bundle(session, records, args.mode == 'replay')
            if args.mode == 'publish' and output['publication'].get('status') == 'published':
                session.commit()
            else:
                session.rollback()
    else:
        with Session(engine) as session:
            output['catalog'] = read_state(session)
        with Session(engine) as session:
            output['plan'] = verify_plan(session)
        assert output['catalog']['overlapping_opening_segments'] == 0, output['catalog']['overlaps']
    print(json.dumps(output, ensure_ascii=False, default=str, indent=2))
    return int(args.mode == 'publish' and output['publication'].get('status') != 'published')


if __name__ == '__main__':
    raise SystemExit(main())
