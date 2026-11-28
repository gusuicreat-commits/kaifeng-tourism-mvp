from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError

from bianliang.accounts.models import AssistantUsage, GuestIdentity
from bianliang.accounts.purge import purge_inactive_guests
from bianliang.jobs.errors import LeaseLost
from bianliang.jobs.handlers import HandlerOutcome
from bianliang.jobs.models import JobEvent, PlanningJob
from bianliang.planning.models import ConflictReport
from bianliang.providers.models import ProviderSnapshot
from bianliang.workspace.models import TravelerNote, Trip
from bianliang.workspace.purge import purge_trip
from tests.assistant_helpers import send
from tests.itinerary_helpers import active_candidate, confirmed_candidate, post_event, s6_candidate
from tests.planning_helpers import enqueue
from tests.s3_helpers import expense
from tests.test_jobs_worker import worker
from tests.test_workspace import BASE, OWNER, create_trip


GUARDS = ('interest_snapshots', 'requirement_revisions', 'expense_records', 'planning_input_snapshots',
          'job_events', 'candidate_plans', 'conflict_reports', 'provider_snapshots', 'itinerary_versions',
          'confirmation_receipts', 'progress_events', 'agent_turns')


def preview(client, identity):
    response = client.get(f'{BASE}/{identity}/deletion-preview', headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def remove(client, identity, version, headers=OWNER):
    return client.delete(f'{BASE}/{identity}', params={'expected_version': version}, headers=headers)


def snapshot(identity):
    return ProviderSnapshot(trip_id=identity, provider='amap', capability='route', cache_key='fixture',
                            params={}, status='ok', data={}, fetched_at=datetime.now(UTC))


def test_full_trip_and_scoped_database_guards(client, db_session, active_candidate):
    candidate = active_candidate
    identity = candidate.trip_id
    other = create_trip(client)['trip_id']
    stale = preview(client, identity)['expected_version']
    post_event(client, candidate)
    expense(client, {'trip_id': str(identity)})
    conversation, _ = send(client, trip=identity, text='同行想拍照',
                           result={'traveler_notes': [{'text': '想拍照', 'quote': '想拍照'}]})
    assert client.post(f'{BASE}/{other}/traveler-notes', headers=OWNER, json={'text': '喜欢拍花'}).status_code == 201
    public, private = snapshot(None), snapshot(identity)
    db_session.add_all([public, private, ConflictReport(trip_id=identity, job_id=candidate.job_id,
        input_snapshot_id=candidate.input_snapshot_id, involved={}, constraints=[], explanation_facts={}, scope='day',
        missing=[], completeness='complete', engine_version='fixture', policy_version='fixture')])
    db_session.commit()
    assert remove(client, identity, stale).status_code == 409
    info = preview(client, identity)
    assert [info[key] for key in ('route_count', 'progress_count', 'expense_count', 'message_count',
                                  'personal_point_count', 'private_query_count')] == [1, 1, 1, 2, 2, 1]
    assert info['traveler_note_count'] == 1
    version = info['expected_version']
    assert remove(client, identity, version, {'X-BL-Owner': 'other'}).status_code == 404
    for table in GUARDS:
        assert db_session.scalar(text(f'SELECT count(*) FROM {table}')) > 0, table
        column = 'engine_version' if table == 'candidate_plans' else 'event_id' if table in ('progress_events', 'job_events') else 'created_at'
        value = "engine_version || 'x'" if table == 'candidate_plans' else column
        for statement in (f'DELETE FROM {table}', f'UPDATE {table} SET {column}={value}'):
            with pytest.raises(IntegrityError) as rejected, db_session.begin_nested():
                db_session.execute(text(statement))
            assert rejected.value.orig.sqlstate == '23514', table
    with db_session.begin_nested() as savepoint:
        db_session.execute(text("SELECT set_config('bianliang.purge_trip', pg_current_xact_id()::text || '/' || :id, true)"), {'id': other})
        for table in GUARDS:
            with pytest.raises(IntegrityError) as rejected, db_session.begin_nested():
                db_session.execute(text(f'DELETE FROM {table}'))
            assert rejected.value.orig.sqlstate == '23514'
        savepoint.rollback()
    with db_session.begin_nested() as savepoint:
        purge_trip(db_session, db_session.get(Trip, identity))
        savepoint.rollback()
    assert preview(client, identity)['expected_version'] == version
    assert remove(client, identity, version).status_code == 204
    for path in (f'{BASE}/{identity}', f'{BASE}/{identity}/itinerary', f'{BASE}/{identity}/deletion-preview',
                 f"/api/v2/assistant/conversations/{conversation['conversation_id']}", f'/api/v2/planning-jobs/{candidate.job_id}'):
        assert client.get(path, headers=OWNER).status_code == 404, path
    assert client.get(f'{BASE}/{other}', headers=OWNER).status_code == 200
    for table in (*GUARDS, 'messages', 'workflow_runs', 'conversations', 'planning_jobs', 'basket_items'):
        assert db_session.scalar(text(f'SELECT count(*) FROM {table}')) == int(table == 'provider_snapshots'), table
    assert db_session.scalar(select(ProviderSnapshot.snapshot_id)) == public.snapshot_id
    assert list(db_session.scalars(select(TravelerNote.text))) == ['喜欢拍花']


def test_running_worker_cannot_checkpoint_or_publish_after_deletion(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [('place:park', 'must')])
    started, resume, wrote = Event(), Event(), Event()

    def handler(ctx):
        ctx.advance('solving')
        ctx.save_on_success(lambda session: wrote.set())
        started.set()
        assert resume.wait(10)
        assert ctx.should_stop()
        with pytest.raises(LeaseLost):
            ctx.checkpoint(lambda session: wrote.set())
        return HandlerOutcome(business_result='feasible')

    runner = worker(sessions, handler)
    claim = runner.claim()
    cancellations = []
    def record(mapper, connection, row):
        if row.to_status == 'cancelled':
            cancellations.append((row.job_id, row.detail['reason']))

    event.listen(JobEvent, 'after_insert', record)
    try:
        with ThreadPoolExecutor() as pool:
            future = pool.submit(runner.execute, claim)
            assert started.wait(10)
            try:
                with sessions.begin() as session:
                    purge_trip(session, session.get(Trip, job.trip_id, with_for_update=True))
            finally:
                resume.set()
            future.result(timeout=10)
        runner.execute(claim)
        assert cancellations == [(job.job_id, 'trip_deleted')]
        assert not wrote.is_set()
        with sessions() as session:
            assert session.get(Trip, job.trip_id) is session.get(PlanningJob, job.job_id) is None
            assert session.scalar(select(func.count()).select_from(JobEvent)) == 0
    finally:
        event.remove(JobEvent, 'after_insert', record)


def test_inactive_guest_removes_only_stale_owner(planning_database):
    sessions = planning_database
    now = datetime.now(UTC)
    with sessions.begin() as session:
        identities = [GuestIdentity(token_hash=str(uuid4()), expires_at=now + timedelta(days=10),
                                    last_used_at=now - timedelta(days=age)) for age in (10, 2)]
        session.add_all(identities)
        session.flush()
        owners = [f'guest:{guest.guest_id}' for guest in identities]
        for owner in owners:
            trip = Trip(owner_ref=owner)
            session.add_all([trip, AssistantUsage(owner_ref=owner, usage_date=now.date(), turns=2)])
            session.flush()
            session.add(TravelerNote(trip_id=trip.trip_id, text=f'备注{owner[-5:]}', source='manual'))
        session.add(AssistantUsage(owner_ref=f'guest:{uuid4()}', usage_date=(now - timedelta(days=10)).date(), turns=1))
    assert purge_inactive_guests(sessions, 7, now=now) == 1
    assert purge_inactive_guests(sessions, 7, now=now) == 0
    with sessions() as session:
        assert list(session.scalars(select(Trip.owner_ref))) == list(session.scalars(select(AssistantUsage.owner_ref))) == owners[1:]
        assert list(session.scalars(select(GuestIdentity.guest_id))) == [identities[1].guest_id]
        assert list(session.scalars(select(TravelerNote.text))) == [f'备注{owners[1][-5:]}']
