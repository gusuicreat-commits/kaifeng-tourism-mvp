from datetime import date
from subprocess import CalledProcessError
import json
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from bianliang.config import Settings
from bianliang.accounts import models as account_models
from bianliang.arrange import models as arrange_models
from bianliang.content import models as content_models  # noqa: F401
from bianliang.content.maintenance import models as maintenance_models  # noqa: F401
from bianliang.db import Base
from bianliang.workflow import models as workflow_models  # noqa: F401
from bianliang.expenses import models as expense_models  # noqa: F401
from bianliang.jobs import models as job_models  # noqa: F401
from bianliang.itinerary import models as itinerary_models  # noqa: F401
from bianliang.planning import models as planning_models  # noqa: F401
from bianliang.providers import models as provider_models  # noqa: F401
from bianliang.requirements import models as requirement_models  # noqa: F401
from bianliang.workspace import models as workspace_models  # noqa: F401
from bianliang.workspace import lodging_models  # noqa: F401
from bianliang.workspace import coverage_models  # noqa: F401
from tests.conftest import run_command
from tests.planning_helpers import PlanningCatalog, enqueue
from tests.test_workspace import OWNER


def legacy_planning_job(session):
    PlanningCatalog(session).seed()
    trip = workspace_models.Trip(owner_ref=OWNER['X-BL-Owner'], basket_revision=1)
    session.add(trip)
    session.flush()
    session.execute(text("""INSERT INTO basket_items (basket_item_id,trip_id,item_id,interest_group,
        priority,added_revision,updated_revision) VALUES (:id,:trip,'place:park','play','must',1,1)"""),
                    {'id': uuid4(), 'trip': trip.trip_id})
    snapshot = workspace_models.InterestSnapshot(trip_id=trip.trip_id, basket_revision=1, participating_groups=['play'],
        entries=[{'item_id': 'place:park', 'interest_group': 'play', 'item_type': 'place', 'priority': 'must',
                  'rank': None, 'expression': {}, 'title': 'park'}])
    session.add(snapshot)
    session.flush()
    trip.current_interest_snapshot_id = snapshot.snapshot_id
    session.flush()
    return enqueue(session, [], trip_id=trip.trip_id)


def test_migration_round_trip_from_empty_database(database_factory):
    with database_factory() as url:
        assert run_command(["-m", "alembic", "heads"], url).stdout.strip() == "0032_expense_covered_stays (head)"
        engine = create_engine(url)
        try:
            assert inspect(engine).get_table_names() == []
            run_command(["-m", "alembic", "upgrade", "head"], url)
            assert set(inspect(engine).get_table_names()) == set(Base.metadata.tables) | {"alembic_version"}
            progress = next(column for column in inspect(engine).get_columns("planning_jobs") if column["name"] == "progress")
            assert str(progress["type"]) == "JSONB" and progress["nullable"]
            run_command(["-m", "alembic", "check"], url)
            assert "diet_labels" in {column["name"] for column in inspect(engine).get_columns("foods")}
            assert "unlimited_turns" in {column["name"] for column in inspect(engine).get_columns("accounts")}
            assert "program_ticket_inclusions" in inspect(engine).get_table_names()
            assert "covered_stays" in {column["name"] for column in inspect(engine).get_columns("expense_records")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "covered_stays" not in {column["name"] for column in inspect(engine).get_columns("expense_records")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "program_ticket_inclusions" not in inspect(engine).get_table_names()
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "unlimited_turns" not in {column["name"] for column in inspect(engine).get_columns("accounts")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "traveler_notes" not in inspect(engine).get_table_names()
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "diet_labels" not in {column["name"] for column in inspect(engine).get_columns("foods")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert 'source' not in {column['name'] for column in inspect(engine).get_columns('basket_items')}
            run_command(["-m", "alembic", "upgrade", "head"], url)
            assert "traveler_notes" in inspect(engine).get_table_names()
            assert 'source' in {column['name'] for column in inspect(engine).get_columns('basket_items')}
            run_command(["-m", "alembic", "downgrade", "0024_accounts"], url)
            assert 'trip_id' not in {column['name'] for column in inspect(engine).get_columns('provider_snapshots')}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "accounts" not in inspect(engine).get_table_names()
            assert "regular_show_sessions" in inspect(engine).get_table_names()
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "regular_show_sessions" not in inspect(engine).get_table_names()
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "variant" not in {column["name"] for column in inspect(engine).get_columns("candidate_plans")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "segment" not in {column["name"] for column in inspect(engine).get_columns("regular_opening_rules")}
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "progress" not in {column["name"] for column in inspect(engine).get_columns("planning_jobs")}
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0019_ticket_validity_days"
            run_command(["-m", "alembic", "upgrade", "head"], url)
            run_command(["-m", "alembic", "downgrade", "base"], url)
            assert inspect(engine).get_table_names() == ["alembic_version"]
            run_command(["-m", "alembic", "upgrade", "head"], url)
            run_command(["-m", "alembic", "upgrade", "head"], url)
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0032_expense_covered_stays"
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname IN "
                                        "('itinerary_versions_immutable', 'confirmation_receipts_immutable', 'progress_events_immutable')")) == 3
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname='provider_snapshots_immutable'")) == 1
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname='interest_snapshots_immutable'")) == 1
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname IN ('requirement_revisions_immutable', 'expense_records_immutable')")) == 2
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname IN ('planning_input_snapshots_immutable', 'job_events_immutable')")) == 2
                assert conn.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgname IN ('candidate_plans_immutable', 'conflict_reports_immutable')")) == 2
        finally:
            engine.dispose()


def test_old_picker_cache_preserves_public_and_attributable_rows(database_factory):
    with database_factory() as url:
        run_command(['-m', 'alembic', 'upgrade', '0024_accounts'], url)
        engine = create_engine(url)
        try:
            public, private, unknown = (uuid4() for _ in range(3))
            with Session(engine) as session, session.begin():
                job = legacy_planning_job(session)
                trip_id = job.trip_id
                session.execute(text("UPDATE places SET longitude=114, latitude=34, coordinate_system='gcj02' WHERE place_id='park'"))
                for identity, location in ((public, '114.000000,34.000000'), (private, '113.000000,33.000000'),
                                           (unknown, '115.000000,35.000000')):
                    session.execute(text("""INSERT INTO provider_snapshots(snapshot_id, provider, capability, cache_key,
                        params, status, fetched_at) VALUES (:id, 'amap', 'regeo', 'test', CAST(:params AS jsonb), 'empty', now())"""),
                        {'id': identity, 'params': json.dumps({'location': location})})
                session.execute(text('UPDATE planning_input_snapshots SET fact_snapshot=CAST(:facts AS jsonb) WHERE input_snapshot_id=:id'),
                                {'id': job.input_snapshot_id, 'facts': json.dumps({'snapshot_id': str(private)})})
            run_command(['-m', 'alembic', 'upgrade', 'head'], url)
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT source FROM basket_items WHERE trip_id=:trip"), {'trip': trip_id}) == 'user'
                assert dict(conn.execute(text('SELECT snapshot_id,trip_id FROM provider_snapshots')).all()) == {public: None, private: trip_id}
        finally:
            engine.dispose()


def test_candidate_variants_preserve_legacy_rows_and_block_lossy_downgrade(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0021_regular_segments"], url)
        engine = create_engine(url)
        try:
            legacy_id = uuid4()
            legacy_insert = """INSERT INTO candidate_plans
                (candidate_id, trip_id, job_id, input_snapshot_id, status, day, interest_outcomes,
                 coverage, meals, costs, assumptions, review, engine_version, policy_version,
                 contract_version, stop_reason, solve_seconds{columns})
                VALUES (:id, :trip, :job, :snapshot, 'confirmable', jsonb_build_object('legacy', true), '[]',
                        '{{}}', '[]', '{{}}', '[]', jsonb_build_object('confirmable', true), 'old', 'old', '1', 'optimal', 0{values})"""
            with Session(engine) as session, session.begin():
                job = legacy_planning_job(session)
                refs = {"trip": job.trip_id, "job": job.job_id, "snapshot": job.input_snapshot_id}
                session.execute(text(legacy_insert.format(columns="", values="")), {**refs, "id": legacy_id})
            run_command(["-m", "alembic", "upgrade", "0022_candidate_variants"], url)
            with engine.connect() as conn:
                row = conn.execute(text("SELECT variant, day, tradeoff_options, transfer_overrides FROM candidate_plans WHERE candidate_id=:id"),
                                   {"id": legacy_id}).one()
                assert tuple(row) == ("default", {"legacy": True}, [], [])
            index = next(index for index in inspect(engine).get_indexes("candidate_plans")
                         if index["name"] == "ix_candidate_plans_job_id")
            assert not index["unique"] and index["column_names"] == ["job_id"]
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT day FROM candidate_plans WHERE candidate_id=:id"), {"id": legacy_id}) == {"legacy": True}
            run_command(["-m", "alembic", "upgrade", "0022_candidate_variants"], url)
            with engine.begin() as conn:
                insert_variant = text(legacy_insert.format(columns=", variant", values=", :variant"))
                conn.execute(insert_variant, {**refs, "id": uuid4(), "variant": "money"})
                for variant in ("default", "money"):
                    with pytest.raises(IntegrityError, match="uq_candidate_job_variant"), conn.begin_nested():
                        conn.execute(insert_variant, {**refs, "id": uuid4(), "variant": variant})
            with pytest.raises(CalledProcessError) as downgrade:
                run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "a planning job has multiple candidates" in downgrade.value.stderr
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0022_candidate_variants"
                assert conn.scalars(text("SELECT variant FROM candidate_plans ORDER BY variant")).all() == ["default", "money"]
        finally:
            engine.dispose()


def test_program_ticket_inclusion_migration_blocks_destructive_downgrade(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0031_program_ticket_inclusions"], url)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                change_set_id = uuid4()
                conn.execute(text(
                    "INSERT INTO content_change_sets (change_set_id, title, status, created_by, source_note) "
                    "VALUES (:id, 'downgrade-check', 'draft', 'test', 'test')"
                ), {"id": change_set_id})
                conn.execute(text(
                    "INSERT INTO content_changes (change_id, change_set_id, object_type, object_id, operation, payload) "
                    "VALUES (:cid, :csid, 'program_ticket_inclusion', 'pti_1', 'create', '{}'::jsonb)"
                ), {"cid": uuid4(), "csid": change_set_id})
                conn.execute(text(
                    "INSERT INTO content_revisions (object_type, object_id, revision, snapshot, origin) "
                    "VALUES ('program_ticket_inclusion', 'pti_1', 1, '{}'::jsonb, 'legacy_import')"
                ))
            with pytest.raises(CalledProcessError) as downgrade:
                run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "program_ticket_inclusion data or history exists" in downgrade.value.stderr
            with engine.connect() as conn:
                assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0031_program_ticket_inclusions"
                assert conn.scalar(text("SELECT count(*) FROM content_changes WHERE object_type = 'program_ticket_inclusion'")) == 1
                assert conn.scalar(text("SELECT count(*) FROM content_revisions WHERE object_type = 'program_ticket_inclusion'")) == 1
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM content_changes WHERE object_type = 'program_ticket_inclusion'"))
                conn.execute(text("DELETE FROM content_revisions WHERE object_type = 'program_ticket_inclusion'"))
            run_command(["-m", "alembic", "downgrade", "-1"], url)
            assert "program_ticket_inclusions" not in inspect(engine).get_table_names()
        finally:
            engine.dispose()


def test_vendor_meal_periods_migration_preserves_existing_rows(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0006_provider_snapshots"], url)
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(text("""INSERT INTO vendors
                    (vendor_id, meal_periods, planning_status, validation_status, rights_status, business_status)
                    VALUES ('existing', ARRAY['lunch'], 'reference', 'unverified', 'internal_only', 'active')"""))
            run_command(["-m", "alembic", "upgrade", "head"], url)
            with engine.connect() as connection:
                row = connection.execute(text("SELECT meal_periods, meal_periods_raw FROM vendors")).one()
                assert tuple(row) == (["lunch"], [])
            run_command(["-m", "alembic", "downgrade", "0006_provider_snapshots"], url)
            assert "meal_periods_raw" not in {column["name"] for column in inspect(engine).get_columns("vendors")}
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT meal_periods FROM vendors")) == ["lunch"]
        finally:
            engine.dispose()


def test_old_lodging_payments_are_bound_to_the_stay_booked_when_paid(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0031_program_ticket_inclusions"], url)
        engine = create_engine(url)
        try:
            first, second, third = date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1)
            with Session(engine) as session, session.begin():
                trip = workspace_models.Trip(owner_ref=OWNER['X-BL-Owner'])
                session.add(trip)
                session.flush()
                trip_id = trip.trip_id
                for night, label in ((first, 'Hotel A'), (second, 'Hotel B'), (third, 'Hotel C')):
                    session.add(lodging_models.OvernightChoice(
                        trip_id=trip_id, night_date=night, kind='user_booked', booked=True, quote={}, provenance={'channel': 'card'},
                        place={'label': label, 'lat': 34.8, 'lon': 114.35, 'coordinate_system': 'wgs84'}, revision=1))
            payment = uuid4()
            with engine.begin() as connection:
                def record(revision, kind, category, nights, minutes, expense_id=None, corrects=None):
                    connection.execute(text("""INSERT INTO expense_records (expense_id, trip_id, expense_revision, kind, amount_minor,
                        currency, category, covered_dates, payment_scope, provenance, corrects_expense_id, created_at)
                        VALUES (:id, :trip, :revision, :kind, 100, 'CNY', :category, :nights, 'full', '{}', :corrects,
                                now() + make_interval(mins => :minutes))"""),
                        {'id': expense_id or uuid4(), 'trip': trip_id, 'revision': revision, 'kind': kind, 'category': category,
                         'nights': nights, 'corrects': corrects, 'minutes': minutes})
                # 前两晚一起付了一笔；第三晚的住宿付款后才定。第二晚的住宿付款后改过，之后再更正那笔付款、顺带加上第三晚。
                record(1, 'payment', 'lodging', [first, second], 1, payment)
                record(2, 'payment', 'tickets', [first], 2)
                connection.execute(text("UPDATE overnight_choices SET updated_at = now() + interval '1 hour' WHERE night_date <> :night"),
                                   {'night': first})
                record(3, 'correction', 'lodging', [first, second, third], 120, corrects=payment)
            run_command(["-m", "alembic", "upgrade", "head"], url)
            with engine.connect() as connection:
                stays = dict(connection.execute(text("SELECT expense_revision, covered_stays FROM expense_records")).all())
            # 坐标统一换成高德坐标再认；看不出付款时是哪家的晚上对不上任何住宿。
            unknown = {'unknown': True}
            a = {'place_id': None, 'label': 'Hotel A', 'point': '34.7992,114.3559'}
            assert stays == {1: {'2026-11-29': a, '2026-11-30': unknown}, 2: None,
                             3: {'2026-11-29': a, '2026-11-30': unknown, '2026-12-01': {**a, 'label': 'Hotel C'}}}
            with engine.connect() as connection:
                # 升级前冻结的规划任务和候选按旧口径算住宿付款：费用版本加一，让它们过期。
                assert connection.scalar(text("SELECT expense_revision FROM trips WHERE trip_id = :trip"), {'trip': trip_id}) == 1
            with Session(engine) as session, pytest.raises(Exception, match='immutable'), session.begin():
                session.execute(text("UPDATE expense_records SET amount_minor = 1"))
            # 有住宿付款记了归属时不许退回去，免得丢掉认不回来的记录。
            with pytest.raises(CalledProcessError) as downgrade:
                run_command(["-m", "alembic", "downgrade", "0031_program_ticket_inclusions"], url)
            assert "lodging payments are bound to stays" in downgrade.value.stderr
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE expense_records DISABLE TRIGGER expense_records_immutable"))
                # 早先按 JSON null 写入的空归属不算记了归属。
                connection.execute(text("UPDATE expense_records SET covered_stays = CASE WHEN expense_revision = 1 "
                                        "THEN 'null'::jsonb END"))
                connection.execute(text("ALTER TABLE expense_records ENABLE TRIGGER expense_records_immutable"))
            run_command(["-m", "alembic", "downgrade", "0031_program_ticket_inclusions"], url)
            assert "covered_stays" not in {column["name"] for column in inspect(engine).get_columns("expense_records")}
        finally:
            engine.dispose()


def test_migration_stay_key_matches_the_planner():
    # 迁移里留了一份住宿的认法，两边必须一致，否则补的旧付款对不上任何住宿。
    import importlib.util
    from pathlib import Path
    from bianliang.planning.costs import UNKNOWN_STAY, stay_key

    path = Path(__file__).parents[1] / "migrations/versions/0032_expense_covered_stays.py"
    spec = importlib.util.spec_from_file_location("migration_0032", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    for place in ({"place_id": "hotel", "label": "A"}, {"label": " A ", "lat": 34.81234, "lon": 114.35678},
                  {"label": "A", "lat": 34.8, "lon": 114.35, "coordinate_system": "wgs84"},
                  {"label": "A", "lat": 34.8, "lon": 114.35, "coordinate_system": "gcj02"}, {"label": "A"}):
        assert migration.stay_key(place) == stay_key(place)
    assert migration.UNKNOWN_STAY == UNKNOWN_STAY


def test_database_constraints_defaults_and_foreign_key_indexes(db_session, imported_data):
    db_session.execute(text("""INSERT INTO place_highlights
        (highlight_id, place_id, name, planning_status, validation_status, rights_status, business_status)
        VALUES ('empty_media', 'p1', 'No media', 'reference', 'unverified', 'internal_only', 'active')"""))
    assert db_session.scalar(text("SELECT media FROM place_highlights WHERE highlight_id='empty_media'")) == []
    db_session.execute(text("""INSERT INTO price_rules
        (price_rule_id, object_type, object_id, planning_status, validation_status, rights_status, business_status)
        VALUES ('price', 'place', 'p1', 'reference', 'unverified', 'internal_only', 'active')"""))
    price = db_session.execute(text("SELECT amount_minor, currency, publish_status, revision, unresolved_refs, is_demo FROM price_rules")).one()
    assert tuple(price) == (None, "CNY", "published", 1, {}, False)
    for statement in (
        "INSERT INTO catalog_items (item_id,item_type,title) VALUES ('bad','place','missing target')",
        "INSERT INTO catalog_items (item_id,item_type,title,place_id,food_id) VALUES ('bad','place','two targets','p1','f1')",
        "INSERT INTO catalog_items (item_id,item_type,title,place_id) VALUES ('bad','food','wrong target','p1')",
        "UPDATE catalog_items SET publish_status='invalid' WHERE item_id='place:p1'",
        "UPDATE vendors SET spiciness='unknown' WHERE vendor_id='v1'",
        "UPDATE vendors SET meal_periods_raw=NULL WHERE vendor_id='v1'",
        "UPDATE places SET publish_status='invalid' WHERE place_id='p1'",
        "INSERT INTO fact_evidence (object_type,object_id,source_id,field) VALUES ('place','p1','src',NULL)",
        "INSERT INTO fact_evidence (object_type,object_id,source_id,field) VALUES ('place','p1','src','')",
        "INSERT INTO content_revisions (object_type,object_id,revision,snapshot,origin) VALUES ('place','p1',2,'{}','legacy_import')",
        "UPDATE content_revisions SET origin='invalid'",
        "UPDATE place_highlights SET media=NULL WHERE highlight_id='hi'",
    ):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.execute(text(statement))
    inspector = inspect(db_session.connection())
    for table in Base.metadata.tables.values():
        indexed = [index["column_names"] for index in inspector.get_indexes(table.name)]
        for foreign_key in inspector.get_foreign_keys(table.name):
            columns = foreign_key["constrained_columns"]
            assert any(names[:len(columns)] == columns for names in indexed), (table.name, columns)


def test_settings_reads_only_environment_and_fixes_timezone(monkeypatch):
    monkeypatch.delenv("BL_DATABASE_URL", raising=False)
    assert Settings().database_url == "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_dev"
    monkeypatch.setenv("BL_DATABASE_URL", "postgresql+psycopg://bianliang@127.0.0.1:5433/custom")
    assert Settings().database_url.endswith("/custom")
    assert Settings().timezone == "Asia/Shanghai"
