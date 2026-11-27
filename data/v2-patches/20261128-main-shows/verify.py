import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.records import MODELS, identity
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.content.models import Program, ShowSession


ROOT = Path(__file__).resolve().parent
KINDS = ('source', 'show_session', 'price_rule')
LOCAL_TIME = ZoneInfo('Asia/Shanghai')


def read_json(path):
    return json.loads((ROOT / path).read_bytes())


def check_archives():
    archives = {}
    keys = set()
    paths = set()
    for row in read_json('raw/manifest.json')['records']:
        assert row['key'] not in keys, row['key']
        keys.add(row['key'])
        if not row.get('path'):
            assert row['failure_kind'], row
            continue
        path = ROOT / row['path']
        compressed = path.read_bytes()
        raw = gzip.decompress(compressed)
        assert sha256(compressed).hexdigest() == row['file_sha256'], path
        assert sha256(raw).hexdigest() == row['sha256'], path
        archives[row['key']] = (row, raw)
        paths.add(path)
    assert paths == set((ROOT / 'raw').glob('*.gz'))
    return archives


def check_links(links, sources, archives):
    assert links
    for link in links:
        source = sources[link['source_id']]
        entry, raw = archives[link['archive']]
        assert source['url'] == entry['url'], link
        assert entry['path'] in source['locator'] and entry['sha256'] in source['locator'], link
        if link['quotes']:
            content = raw.decode(entry['encoding'], errors='replace')
            assert all(quote and quote in content for quote in link['quotes']), link
        else:
            assert entry['content_type'].startswith('image/') or (
                entry['content_type'] == 'application/pdf' and link.get('transcription')
            ), link


def check_daily_evidence(rows, archives, sources):
    assert len(rows) == 14
    for row in rows:
        day = row['business_date']
        _, raw = archives[row['channel_archive']]
        data = json.loads(raw)['data']
        assert data['useDate'] == day, row
        offers = [offer for offer in data['priceList'] if str(offer['productId']) == row['product_id']
                  and offer['ticketName'] == row['channel_original'] and offer['canOrder'] is True]
        assert len(offers) == 1 and round(offers[0]['qunarPrice'] * 100) == row['amount_minor'], row
        assert row['channel_time'].replace('–', '-') in row['channel_original'], row
        assert row['official_source_id'] in sources
        assert row['official_time'] is None and row['validation_status'] == 'unverified'


def read_bundle():
    archives = check_archives()
    records = [(kind, row) for kind in KINDS if (ROOT / f'{kind}.json').exists()
               for kind, row in parse_file((ROOT / f'{kind}.json').read_bytes(), kind)]
    sources = {row['source_id']: row for kind, row in records if kind == 'source'}
    audit = read_json('evidence.json')
    draft = read_json('regular_show_session.draft.json')['records']
    assert len({row['regular_show_session_id'] for row in draft}) == len(draft)
    assert {row['program_id'] for row in draft} == {row['program_id'] for row in audit['recommended']}
    for row in [*draft, *audit['recommended'], *audit['other_candidates']]:
        assert row['validation_status'] == 'unverified'
        if row['evidence']:
            check_links(row['evidence'], sources, archives)
    for row in draft:
        assert row['source_id'] in {link['source_id'] for link in row['evidence']}, row
        assert len(row['starts_local']) == (row['listed_show_count'] or 0), row
        assert row['weekdays'] is row['valid_from'] is row['valid_to'] is None, row
        alternative = row['alternative_timetable']
        if alternative:
            assert alternative['conflicts'] == (alternative['starts_local'] != row['starts_local']), row
            assert alternative['source_id'] in {link['source_id'] for link in row['evidence']}, row
    for kind, row in records:
        assert row['validation_status'] == 'unverified'
        if kind != 'source':
            links = audit['facts'][identity(kind, row)]
            check_links(links, sources, archives)
            assert {link['source_id'] for link in links} == set(row['source_ids'])
    check_daily_evidence(audit['d26_daily_comparison'], archives, sources)
    return records, draft, audit, len(archives)


def program_snapshot(session):
    return tuple(session.execute(select(Program.program_id, Program.planning_status).order_by(Program.program_id)))


def channel_snapshot(session):
    statement = select(ShowSession.session_id, ShowSession.starts_at, ShowSession.ends_at,
                       ShowSession.publish_status, ShowSession.revision)
    return tuple(session.execute(statement.where(ShowSession.session_id.like('show_d26_%')).order_by(ShowSession.session_id)))


def existing_rows(session, records):
    return sum(session.get(MODELS[kind], identity(kind, row)) is not None for kind, row in records)


def check_database(session, records, audit, replay):
    programs = program_snapshot(session)
    channels = channel_snapshot(session)
    assert len(channels) == len(audit['d26_daily_comparison']) == 14
    day_records = {row['session_id']: row for row in audit['d26_daily_comparison']}
    assert {row.session_id for row in channels} == day_records.keys()
    for row in channels:
        start = row.starts_at.astimezone(LOCAL_TIME)
        end = row.ends_at.astimezone(LOCAL_TIME)
        fact = day_records[row.session_id]
        assert start.date().isoformat() == fact['business_date']
        assert f'{start:%H:%M}–{end:%H:%M}' == fact['channel_time']
    existing = existing_rows(session, records)
    assert existing == (len(records) if replay else 0), existing
    change_set = create_change_set(session, records, title='D27 首发主要演出资料' + ('复导' if replay else ''),
                                   source_note='D27 字段证据见 evidence.json 与 raw/manifest.json')
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    result = {'change_set_id': str(change_set.change_set_id), 'validation_state': change_set.status,
              'records': dict(Counter(kind for kind, _ in records))}
    for level in ('errors', 'warnings'):
        result[level] = [{'object_type': row.object_type, 'object_id': row.object_id, **issue}
                         for row in changes for issue in row.validation[level]]
    if replay:
        assert len(result['errors']) == len(records), result
        assert all(issue['code'] == 'object_already_exists' for issue in result['errors']), result
        try:
            publish(session, change_set.change_set_id)
        except MaintenanceError as error:
            assert error.status_code == 409 and error.body.get('detail') == 'change_set_not_validated'
            result['publish_refused'] = {'status_code': error.status_code, **error.body}
        else:
            raise AssertionError('replay unexpectedly published')
    else:
        assert not result['errors'], result
        published, _ = publish(session, change_set.change_set_id)
        assert published.status == 'published', published.status
        result['published'] = True
    assert existing_rows(session, records) == len(records)
    assert program_snapshot(session) == programs and channel_snapshot(session) == channels
    result['unchanged_programs'] = len(programs)
    result['unchanged_d26_sessions'] = len(channels)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('check', 'publish', 'replay'))
    mode = parser.parse_args().mode
    records, draft, audit, count = read_bundle()
    output = {'archive_files_checked': count, 'draft_records': len(draft), 'importable_records': len(records)}
    if mode != 'check':
        engine = create_engine('postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d27')
        try:
            with Session(engine) as session:
                output['publication'] = check_database(session, records, audit, mode == 'replay')
                if mode == 'publish':
                    session.commit()
                else:
                    session.rollback()
        finally:
            engine.dispose()
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
