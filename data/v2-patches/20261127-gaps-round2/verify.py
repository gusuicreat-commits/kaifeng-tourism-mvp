import argparse
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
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
DATES = (date(2026, 11, 29), date(2026, 12, 4), date(2026, 12, 20))
START = date(2026, 11, 27)
PROGRAM = 'prg_wb_000009'
PARK = 'pl_wb_000001'
PLACES = ('yunuo', 'yudian', 'aisijia', 'pl_wb_000004')
VENDORS = ('ven_wb_000008', 'ven_wb_000028', 'ven_wb_000004', 'ven_wb_000027')
PARTY = {'size': 1, 'breakdown': {'adult': 1}}
KINDS = ('source', 'place_entrance', 'regular_opening_rule', 'show_session', 'ticket_product',
         'ticket_coverage', 'price_rule', 'food_supply')


def read_bundle():
    manifest = json.loads((ROOT / 'raw/manifest.json').read_bytes())['records']
    bodies = {}
    archived = set()
    for entry in manifest:
        if not entry.get('path'):
            assert entry['failure_kind'], entry
            continue
        path = ROOT / entry['path']
        archive = path.read_bytes()
        body = gzip.decompress(archive)
        assert sha256(archive).hexdigest() == entry['file_sha256'], path
        assert sha256(body).hexdigest() == entry['sha256'], path
        archived.add(path)
        bodies[entry['key']] = body
    assert archived == set((ROOT / 'raw').glob('*.gz'))
    records = [record for kind in KINDS if (path := ROOT / f'{kind}.json').is_file()
               for record in parse_file(path.read_bytes(), kind)]
    audit = json.loads((ROOT / 'evidence.json').read_bytes())
    evidence = audit['facts']
    sources = {row['source_id']: row for kind, row in records if kind == 'source'}
    shows = {row['session_id']: row for kind, row in records if kind == 'show_session'}
    quotes = {row['object_id']: row for kind, row in records if kind == 'price_rule' and row['object_type'] == 'ticket_product'}
    cited_sources = set()
    for kind, row in records:
        if kind != 'ticket_coverage':
            assert row['validation_status'] == 'unverified', row
        if kind == 'source':
            continue
        key = row[{'show_session': 'session_id', 'regular_opening_rule': 'rule_id',
                   'place_entrance': 'entrance_id', 'food_supply': 'supply_id',
                   'price_rule': 'price_rule_id', 'ticket_product': 'ticket_product_id'}.get(kind, 'covered_id')]
        if kind == 'ticket_coverage':
            key = '|'.join(row[field] for field in ('ticket_product_id', 'covered_type', 'covered_id'))
        links = evidence[key]
        assert links and ({link['source_id'] for link in links} == set(row.get('source_ids', ()))
                          or kind == 'ticket_coverage'), key
        for link in links:
            source = sources[link['source_id']]
            assert link['quote'] in bodies[link['archive']].decode('utf-8'), link
            assert link['archive'] in source['locator'], link
            cited_sources.add(link['source_id'])
    assert sources.keys() == cited_sources
    selected = {row['session_id'] for row in audit['show_dates'].values() if row['status'] == 'imported_reference'}
    assert selected == shows.keys()
    for day, observation in audit['show_dates'].items():
        if observation['status'] != 'imported_reference':
            continue
        entry = observation['selected_offer']
        data = json.loads(bodies[entry['archive']])['data']
        assert data['useDate'] == day == shows[observation['session_id']]['business_date']
        offer = next(row for row in data['priceList'] if row['productId'] == entry['product_id']
                     and row['ticketName'] == entry['ticket_name'] and row['canOrder'] is True)
        show = shows[observation['session_id']]
        assert f'{show["starts_at"][11:16]}-{show["ends_at"][11:16]}' in offer['ticketName']
        assert Decimal(str(offer['qunarPrice'])) * 100 == observation['amount_minor'] == quotes[f'tkt_d26_djmh_{day.replace("-", "")}']['amount_minor']
    return records, len(archived)


def import_bundle(session, records, replay):
    change_set = create_change_set(session, records, title='D26 剩余资料缺口复查' + ('复导' if replay else ''),
                                   source_note='D26 字段证据见 evidence.json 与 raw/manifest.json')
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    result = {'id': str(change_set.change_set_id), 'validation_status': change_set.status,
              'records': dict(Counter(kind for kind, _ in records))}
    for level in ('errors', 'warnings'):
        result[level] = [{'object_type': row.object_type, 'object_id': row.object_id, **issue}
                         for row in changes for issue in row.validation[level]]
    if result['errors'] and not replay:
        return result
    try:
        published, _ = publish(session, change_set.change_set_id)
    except MaintenanceError as error:
        if not replay or error.status_code != 409 or error.body.get('detail') != 'change_set_not_validated':
            raise
        result['publish_refused'] = {'status_code': error.status_code, **error.body}
    else:
        assert not replay
        result.update(status=published.status, published_at=published.published_at.isoformat())
    return result


def windows(facts, place_id, day):
    return [(rule, window) for rule in facts.opening(place_id, day) if (window := opening_window(facts, rule, day))]


def ticket_quotes(facts, detail, day):
    return [choice.price for choice in ticket_candidates(facts, detail, day, PARTY, set(),
                                                         coverage=ticket_coverage(facts), prices={})
            if choice.price and choice.price['known']]


def read_date(facts, day):
    places = {place_id: [{'window_min': window, **opening_identity(rule),
                          'prices': ticket_quotes(facts, {'place_id': place_id, **opening_identity(rule)}, day)}
                         for rule, window in windows(facts, place_id, day)] for place_id in PLACES}
    vendors = {vendor: {'windows': [span for _, span in windows(facts, facts.get('vendor', vendor)['place_id'], day)],
                        'price': price(facts, 'vendor', vendor, day, PARTY),
                        'supplies': [row['food_id'] for row in facts.find('supply', vendor_id=vendor)
                                     if available_supply(facts, row, day)]} for vendor in VENDORS}
    shows = [{'session_id': row['session_id'], 'window_min': span,
              'prices': ticket_quotes(facts, {'session_id': row['session_id'], 'program_id': PROGRAM}, day)}
             for row in facts.find('session', program_id=PROGRAM, business_date=str(day))
             if (span := session_window(facts, row, day))]
    return {'places': places, 'vendors': vendors, 'shows': shows}


def read_state(session):
    session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
    facts = Facts(load_facts(session))
    days = [START + timedelta(days=offset) for offset in range(31)]
    overlaps = [(str(day), place_id, left, right) for day in days for place_id in facts.rows['place']
                for left, right in pairwise(sorted(span for _, span in windows(facts, place_id, day)))
                if left[1] > right[0]]
    assert not overlaps, overlaps
    return {'dates': {str(day): read_date(facts, day) for day in DATES}, 'overlapping_opening_segments': len(overlaps),
            'show_dates': {str(day): [row['session_id'] for row in facts.find('session', program_id=PROGRAM,
                                                                             business_date=str(day))
                                      if session_window(facts, row, day)] for day in days}}


def verify_plan(session, day, expected):
    session.execute(text('SET TRANSACTION READ ONLY'))
    park, program = f'place:{PARK}', f'program:{PROGRAM}'
    point = {'place_id': PARK, 'label': '清明上河园', 'coordinate_system': 'unknown'}
    doc = document(dates={'start_date': str(day), 'end_date': str(day)}, party=PARTY,
                   day_windows={'default': {'start': '14:00', 'end': '21:30'}, 'overrides': {}},
                   start_point=point, end_point=point, visit_durations={},
                   meal_authorizations={'meals': [], 'snack_substitutions': []})
    snapshot = prepare('d26-plan', entries(session, [(park, 'must'), (program, 'must')]), doc, ['play'], day,
                       load_facts(session), FixtureTransferProvider(default_minutes=12))
    assert snapshot['business_result'] is None, snapshot['gaps']
    solved = solve(PlannerInput.model_validate(snapshot['planner_input']))
    assert solved.status == 'feasible', solved
    checked = review(snapshot, solved.schedule)
    assert checked['confirmable'], checked
    assert {row['item_id'] for row in interest_outcomes(snapshot, solved) if row['status'] == 'scheduled'} == {park, program}
    schedule = [{'start': row.start, 'end': row.end, 'detail': snapshot['activity_details'][row.activity_id]}
                for row in solved.schedule if row.activity_id in snapshot['activity_details']]
    assert any(row['detail'].get('session_id') == expected and row['start'] >= 18 * 60 for row in schedule), schedule
    costs = candidate_costs(snapshot, candidate_days(snapshot, solved.schedule))
    assert any(row.get('known') and row.get('amount_minor', 0) > 0 and row.get('ticket_product_id', '').startswith('tkt_d26_')
               for row in costs['items']), costs
    return {'status': solved.status, 'review': checked, 'schedule': schedule, 'costs': costs,
            'transport': 'FixtureTransferProvider, 12 minutes per transfer'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['publish', 'inspect', 'replay'])
    args = parser.parse_args()
    engine = create_engine('postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d26')
    records, count = read_bundle()
    output = {'archive_files_checked': count}
    if args.mode in ('publish', 'replay'):
        assert records, 'no importable evidence'
        with Session(engine) as session:
            output['publication'] = import_bundle(session, records, args.mode == 'replay')
            if args.mode == 'publish' and output['publication'].get('status') == 'published':
                session.commit()
            else:
                session.rollback()
    else:
        with Session(engine) as session:
            output['catalog'] = read_state(session)
        slots = [row for kind, row in records if kind == 'show_session']
        if slots:
            chosen = next((row for row in slots if row['business_date'] == '2026-12-04'), slots[0])
            with Session(engine) as session:
                output['plan'] = verify_plan(session, date.fromisoformat(chosen['business_date']), chosen['session_id'])
    print(json.dumps(output, ensure_ascii=False, default=str, indent=2))
    return int(args.mode == 'publish' and output['publication'].get('status') != 'published')


if __name__ == '__main__':
    raise SystemExit(main())
