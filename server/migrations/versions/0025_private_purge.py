import re

from alembic import op
import sqlalchemy as sa

from bianliang.providers.coordinates import gcj02_point

revision = '0025_private_purge'
down_revision = '0024_accounts'
branch_labels = None
depends_on = None

GUARDS = {
    'interest_snapshots': 'reject_interest_snapshot_mutation',
    'planning_input_snapshots': 'guard_planning_input_snapshot',
    'candidate_plans': 'guard_candidate_plan',
    **dict.fromkeys(('requirement_revisions', 'expense_records', 'job_events', 'conflict_reports',
                     'provider_snapshots', 'itinerary_versions', 'confirmation_receipts', 'progress_events',
                     'agent_turns'), 'reject_trip_record_mutation'),
}


def expire_unattributed_map_cache():
    db = op.get_bind()
    points = set()
    weather_points = set()
    for coordinates in db.execute(sa.text('SELECT longitude, latitude, coordinate_system FROM places')):
        point = gcj02_point(*coordinates)
        if point:
            points.add(f'{point[0]:.6f},{point[1]:.6f}')
            weather_points.add(f'{point[0]:.2f},{point[1]:.2f}')
    uncertain = set(db.scalars(sa.text('''SELECT snapshot_id::text FROM provider_snapshots WHERE
        (capability = 'route' AND EXISTS (SELECT 1 FROM unnest(ARRAY[params->>'origin',params->>'destination']) AS p
           WHERE p IS NOT NULL AND NOT (p = ANY(CAST(:points AS text[]))))) OR
        (capability = 'regeo' AND NOT (params->>'location' = ANY(CAST(:points AS text[])))) OR
        (capability = 'poi_search' AND NOT EXISTS (SELECT 1 FROM places WHERE name = params->>'keywords')) OR
        (capability = 'weather_daily' AND NOT EXISTS (SELECT FROM places WHERE place_id = params->>'place_id')
           AND NOT (concat_ws(',', params->>'lon', params->>'lat') = ANY(CAST(:weather AS text[]))))'''),
        {'points': sorted(points), 'weather': sorted(weather_points)}))
    if not uncertain:
        return
    owners = {}
    reference = re.compile(r'"(?:snapshot_id|provider_snapshot_id|source_ref)":\s*"([0-9a-f-]{36})"')
    for query in (
        'SELECT trip_id, to_jsonb(s)::text FROM planning_input_snapshots s',
        'SELECT trip_id, to_jsonb(c)::text FROM candidate_plans c',
        'SELECT trip_id, to_jsonb(v)::text FROM itinerary_versions v',
        'SELECT c.trip_id, to_jsonb(t)::text FROM agent_turns t JOIN workflow_runs r USING (run_id) '
        'JOIN conversations c USING (conversation_id) WHERE c.trip_id IS NOT NULL',
    ):
        for trip, document in db.execute(sa.text(query)).yield_per(16):
            for identity in set(reference.findall(document)) & uncertain:
                owners.setdefault(identity, set()).add(trip)
    owned = [{'id': identity, 'trip': next(iter(trips))} for identity, trips in owners.items() if len(trips) == 1]
    if owned:
        db.execute(sa.text('UPDATE provider_snapshots SET trip_id=:trip WHERE snapshot_id=CAST(:id AS uuid)'), owned)
    db.execute(sa.text('DELETE FROM provider_snapshots WHERE trip_id IS NULL AND snapshot_id = ANY(CAST(:ids AS uuid[]))'),
               {'ids': sorted(uncertain)})


def upgrade():
    op.add_column('provider_snapshots', sa.Column('trip_id', sa.Uuid(), sa.ForeignKey('trips.trip_id', name='fk_provider_trip')))
    op.create_index('ix_provider_snapshots_trip_id', 'provider_snapshots', ['trip_id'])
    op.add_column('guest_identities', sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.execute("UPDATE guest_identities SET last_used_at = expires_at - interval '30 days'")
    op.create_index('ix_guest_identities_last_used_at', 'guest_identities', ['last_used_at'])
    for name in ('deletion_token_hash', 'deletion_trip_digest'):
        op.add_column('account_sessions', sa.Column(name, sa.Text()))
    op.add_column('account_sessions', sa.Column('deletion_expires_at', sa.DateTime(timezone=True)))
    op.execute("""DELETE FROM assistant_daily_usage u WHERE owner_ref LIKE 'guest:%' AND NOT EXISTS
                  (SELECT 1 FROM guest_identities g WHERE u.owner_ref = 'guest:' || g.guest_id::text)""")
    op.execute('''CREATE FUNCTION guard_private_record_delete() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE row_trip uuid; row_conversation uuid; tx text := pg_current_xact_id()::text || '/';
        BEGIN
          IF TG_TABLE_NAME = 'job_events' THEN
            SELECT trip_id INTO row_trip FROM planning_jobs WHERE job_id = OLD.job_id;
          ELSIF TG_TABLE_NAME = 'agent_turns' THEN
            SELECT c.trip_id, c.conversation_id INTO row_trip, row_conversation FROM workflow_runs r
              JOIN conversations c USING (conversation_id) WHERE r.run_id = OLD.run_id;
            IF row_trip IS NULL AND tx || row_conversation::text = current_setting('bianliang.purge_conversation', true)
              THEN RETURN OLD; END IF;
          ELSE row_trip := OLD.trip_id;
          END IF;
          IF tx || row_trip::text = current_setting('bianliang.purge_trip', true) THEN RETURN OLD; END IF;
          RAISE EXCEPTION '% is immutable', TG_TABLE_NAME USING ERRCODE = '23514';
        END; $$''')
    for table, guard in GUARDS.items():
        op.execute(f'DROP TRIGGER {table}_immutable ON {table}')
        if table == 'provider_snapshots':
            expire_unattributed_map_cache()
        op.execute(f'CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION {guard}()')
        op.execute(f'CREATE TRIGGER {table}_purge_guard BEFORE DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION guard_private_record_delete()')


def downgrade():
    for table, guard in GUARDS.items():
        op.execute(f'DROP TRIGGER {table}_purge_guard ON {table}')
        op.execute(f'DROP TRIGGER {table}_immutable ON {table}')
        if table == 'provider_snapshots':
            if op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT FROM provider_snapshots WHERE trip_id IS NOT NULL)')):
                raise RuntimeError('Cannot drop ownership of private provider snapshots')
        op.execute(f'CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION {guard}()')
    op.execute('DROP FUNCTION guard_private_record_delete()')
    for name in ('deletion_token_hash', 'deletion_trip_digest', 'deletion_expires_at'):
        op.drop_column('account_sessions', name)
    op.drop_column('guest_identities', 'last_used_at')
    op.drop_column('provider_snapshots', 'trip_id')
