from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, func, select, text

from bianliang.content import models as m
from bianliang.content.maintenance import service
from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set
from bianliang.content.maintenance.records import snapshot
from bianliang.itinerary import confirmation
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.schemas import ConfirmItinerary
from tests.conftest import run_command
from tests.itinerary_helpers import confirm_body, generate
from tests.maintenance_helpers import fact, import_batch, import_records, maintainer, publish, validate
from tests.planning_helpers import prepared
from tests.test_workspace import OWNER


def test_maintenance_migration_preserves_existing_relations(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0008_itinerary"], url)
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(text("""INSERT INTO sources
                    (source_id,name,source_type,planning_status,validation_status,rights_status,business_status)
                    VALUES ('src','Source','document','reference','unverified','internal_only','active');
                    INSERT INTO places (place_id,name,place_type,planning_status,validation_status,rights_status,business_status)
                    VALUES ('p','Place','scenic','reference','unverified','internal_only','active');
                    INSERT INTO ticket_products (ticket_product_id,name,planning_status,validation_status,rights_status,business_status)
                    VALUES ('ticket','Ticket','reference','unverified','internal_only','active');
                    INSERT INTO ticket_coverages (ticket_product_id,covered_type,covered_id) VALUES ('ticket','place','p');
                    INSERT INTO fact_evidence (object_type,object_id,source_id) VALUES ('place','p','src');
                    INSERT INTO catalog_items (item_id,item_type,place_id,title) VALUES ('place:p','place','p','Place')"""))
            run_command(["-m", "alembic", "upgrade", "head"], url)
            with engine.connect() as connection:
                for table in ("ticket_coverages", "fact_evidence", "catalog_items"):
                    assert tuple(connection.execute(text(f"SELECT revision,publish_status FROM {table}")).one()) == (1, "published")
            run_command(["-m", "alembic", "downgrade", "0008_itinerary"], url)
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT count(*) FROM ticket_coverages")) == 1
                assert connection.scalar(text("SELECT object_id FROM fact_evidence")) == "p"
                assert connection.scalar(text("SELECT title FROM catalog_items")) == "Place"
            run_command(["-m", "alembic", "upgrade", "head"], url)
            run_command(["-m", "alembic", "check"], url)
        finally:
            engine.dispose()


def test_two_publications_with_the_same_base_revision_cannot_both_win(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        original = snapshot(session.get(m.Place, "park"))
        drafts = [create_change_set(session, [("place", {**original, "name": name, "operation": "update", "base_revision": 1})],
                                    title=name, source_note="") for name in ("First", "Second")]
        for draft in drafts:
            service.validate_change_set(session, draft.change_set_id)

    def publish_one(change_set_id):
        try:
            with sessions.begin() as session:
                service.publish(session, change_set_id)
            return "published"
        except MaintenanceError as error:
            assert error.status_code == 409 and error.body["detail"] == "revision_conflict"
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(publish_one, [draft.change_set_id for draft in drafts])) == ["conflict", "published"]
    with sessions() as session:
        assert session.get(m.Place, "park").revision == 2
        assert session.scalar(select(func.count()).select_from(m.ContentRevision).where(m.ContentRevision.object_type == "place")) == 1


def test_publication_between_confirmation_precheck_and_commit_is_detected(planning_database, monkeypatch):
    sessions = planning_database
    candidate = generate(sessions, selections=[("place:park", "must")])
    with sessions.begin() as session:
        draft = create_change_set(session, [("place", {"operation": "withdraw", "object_id": "park", "base_revision": 1, "payload": {}})],
                                  title="Withdraw park", source_note="")
        service.validate_change_set(session, draft.change_set_id)
    original = confirmation.precheck

    def precheck_then_publish(session, *args):
        result = original(session, *args)
        session.commit()
        with sessions.begin() as publisher:
            service.publish(publisher, draft.change_set_id)
        return result

    monkeypatch.setattr(confirmation, "precheck", precheck_then_publish)
    with sessions() as session, pytest.raises(ItineraryError) as caught:
        confirmation.confirm(session, candidate.trip_id, OWNER["X-BL-Owner"], ConfirmItinerary(**confirm_body(candidate)))
    assert caught.value.body["detail"] == "facts_changed"
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ItineraryVersion)) == 0


def test_source_less_facts_fail_the_same_preparation_used_by_recheck(db_session, planning_catalog):
    assert prepared(db_session, [("place:park", "must"), ("program:show1", "must")])["business_result"] is None
    db_session.execute(delete(m.FactEvidence).where(m.FactEvidence.object_type.in_(["session", "opening_rule"])))
    result = prepared(db_session, [("place:park", "must"), ("program:show1", "must")])
    assert result["business_result"] == "need_facts"
    assert {gap["field"] for gap in result["gaps"]} >= {"session_time", "opening_rules"}


def test_explicit_evidence_identity_does_not_collide_with_generated_evidence(client, planning_catalog, maintainer, db_session):
    next_id = db_session.scalar(text("SELECT nextval(pg_get_serial_sequence('fact_evidence','evidence_id'))")) + 1
    draft = import_batch(client, [
        ("food", [fact(food_id="new-food", name="Food", source_ids=["planning-fixture"])]),
        ("fact_evidence", [{"evidence_id": next_id, "object_type": "place", "object_id": "park", "source_id": "planning-fixture", "field": "description"}]),
    ])
    publish(client, validate(client, draft))
    assert db_session.get(m.FactEvidence, next_id).field == "description"
    generated = db_session.scalar(select(m.FactEvidence).where(m.FactEvidence.object_type == "food", m.FactEvidence.object_id == "new-food"))
    assert generated.evidence_id > next_id


@pytest.mark.parametrize("kind,record,error", [
    ("place", fact(place_id="bad", name="", place_type="scenic"), "empty_required_field"),
    ("place", fact(place_id="bad", name="Place", place_type="scenic", validation_status="verified"), "verification_metadata_required"),
    ("place", fact(place_id="bad", name="Place", place_type="scenic", effective_from="2026-11-21T00:00:00Z", effective_to="2026-11-20T00:00:00Z"), "end_must_follow_start"),
])
def test_invalid_metadata_is_reported_without_publication(client, planning_catalog, maintainer, kind, record, error):
    result = validate(client, import_records(client, kind, [record]), expected="draft")
    assert error in {entry["code"] for entry in result["errors"]}
