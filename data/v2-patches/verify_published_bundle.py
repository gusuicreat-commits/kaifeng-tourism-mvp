import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
from uuid import UUID

from sqlalchemy import select, text


def read_bundle(directory, nested):
    from bianliang.content.maintenance.imports import parse_file
    from bianliang.content.maintenance.records import MODELS, identity

    pattern = '*/publish/*.json' if nested else '*.json'
    result = {}
    for path in sorted(directory.glob(pattern)):
        if path.stem not in MODELS:
            continue
        for kind, record in parse_file(path.read_bytes(), path.stem):
            operation = record.get('operation', 'create')
            payload = record.get('payload', {key: value for key, value in record.items()
                                             if key not in ('operation', 'base_revision')})
            object_id = record.get('object_id') if 'payload' in record else None
            key = kind, object_id or identity(kind, payload)
            if key in result:
                raise ValueError(f'duplicate bundle record: {key}')
            result[key] = operation, record.get('base_revision'), payload
    return result


def check(session, expected, change_set_id):
    from bianliang.content.models import ContentRevision, FactEvidence
    from bianliang.content.maintenance.records import (
        canonical, effective_payload, get_record, record_diff, snapshot, values_for_write,
    )
    from bianliang.content.maintenance.service import changes_for, get_change_set

    change_set = get_change_set(session, change_set_id)
    changes = {(row.object_type, row.object_id): row for row in changes_for(session, change_set_id)}
    revisions = {(row.object_type, row.object_id): row for row in session.scalars(
        select(ContentRevision).where(ContentRevision.change_set_id == change_set_id))}
    links = {(canonical(row.object_type), row.object_id, row.source_id) for row in session.scalars(
        select(FactEvidence).where(FactEvidence.publish_status == 'published', FactEvidence.field.is_(None)))}
    errors = []
    superseded = []
    exact = 0
    if change_set.status != 'published' or change_set.published_at is None:
        errors.append({'issue': 'change_set_not_published'})
    for key in sorted(expected.keys() ^ changes.keys()):
        errors.append({'object': key, 'issue': 'missing_from_change_set' if key in expected else 'extra_change'})
    for key in sorted(expected.keys() & changes.keys()):
        kind, object_id = key
        operation, base_revision, payload = expected[key]
        change = changes[key]
        history = revisions.get(key)
        current = get_record(session, kind, object_id)
        problems = []
        if (change.operation, change.base_revision, change.payload) != (operation, base_revision, payload):
            problems.append('bundle_differs_from_stored_change')
        if history is None or current is None:
            problems.append('missing_revision_or_current_record')
        else:
            released = history.snapshot
            status = 'withdrawn' if operation == 'withdraw' else 'published'
            if released['publish_status'] != status:
                problems.append('unexpected_published_status')
            if operation != 'withdraw' and values_for_write(kind, released) != values_for_write(
                    kind, effective_payload(change, history.before_snapshot)):
                problems.append('publication_differs_from_expected_fields')
            if operation == 'withdraw' and any(released.get(field) != value for field, value in payload.items()):
                problems.append('withdrawal_differs_from_expected_fields')
            present = snapshot(current)
            diff = record_diff(released, present)
            if released['publish_status'] != current.publish_status:
                diff['publish_status'] = {'before': released['publish_status'], 'after': current.publish_status}
            if not diff:
                exact += 1
            elif current.revision > history.revision:
                later = session.scalar(select(ContentRevision).where(
                    ContentRevision.object_type == kind, ContentRevision.object_id == object_id,
                    ContentRevision.revision == current.revision))
                if later and later.snapshot == present:
                    superseded.append({'object': key, 'fields': sorted(diff),
                                       'change_set_id': later.change_set_id})
                else:
                    problems.append('current_fields_differ_without_matching_revision')
            else:
                problems.append('current_fields_differ_without_later_revision')
        absent_links = sorted(source_id for source_id in payload.get('source_ids', [])
                              if (kind, object_id, source_id) not in links)
        if absent_links:
            problems.append({'missing_source_links': absent_links})
        if problems:
            errors.append({'object': key, 'issues': problems})
    return {'change_set_id': change_set_id, 'published_at': change_set.published_at,
            'bundle_records': len(expected), 'by_type': dict(sorted(Counter(key[0] for key in expected).items())),
            'current_exact': exact, 'later_revision_count': len(superseded), 'later_revisions': superseded,
            'errors': errors}


def main(path, change_set_id, *, nested=False):
    parser = argparse.ArgumentParser(description='Compare the bundle, publication revisions and current records (read-only).')
    parser.add_argument('database')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z][a-z0-9_]*', args.database):
        parser.error('database must be a local PostgreSQL database name')
    os.environ['BL_DATABASE_URL'] = f'postgresql+psycopg://bianliang@127.0.0.1:5433/{args.database}'
    from bianliang.db import SessionLocal

    bundle = read_bundle(Path(path).resolve().parent, nested)
    with SessionLocal() as session, session.begin():
        session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        result = check(session, bundle, UUID(change_set_id))
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))
    return int(bool(result['errors']))
