from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError

from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.fact_gaps import list_open_gaps, record_gap, resolve_gap
from bianliang.workspace.models import FactGap
from tests.test_workspace import BASE, create_trip, read_trip


@pytest.mark.parametrize("status", ["resolved", "not_applicable"])
def test_fact_gap_lifecycle_and_trip_open_count(client, db_session, status):
    trip = create_trip(client)
    trip_id = UUID(trip["trip_id"])
    gap = record_gap(
        db_session, trip_id, object_type="program", object_id="missing-session", field="starts_at",
        target_date=date(2026, 11, 17), reason="no_dated_session", requirement="blocking",
        job_ref="job-ref", input_ref="input-ref",
    )
    assert gap.status == "open" and gap.resolution is None
    assert gap.job_ref == "job-ref" and gap.input_ref == "input-ref" and gap.target_date == date(2026, 11, 17)
    assert gap.created_at.tzinfo is not None and gap.updated_at.tzinfo is not None
    assert db_session.scalar(text("SELECT resolution IS NULL FROM fact_gaps WHERE gap_id=:gap"), {"gap": gap.gap_id}) is True
    assert list_open_gaps(db_session, trip_id) == [gap]
    view = read_trip(client, trip)
    assert view == {**trip, "open_fact_gaps": 1}
    evidence = {"source_ref": "verified-date-fact", "applies": status == "resolved"}
    resolved = resolve_gap(db_session, trip_id, gap.gap_id, status=status, resolution=evidence)
    assert resolved.status == status and resolved.resolution == evidence
    assert list_open_gaps(db_session, trip_id) == []
    assert read_trip(client, trip) == trip
    assert client.get(f"{BASE}/{trip_id}/fact-gaps").status_code == 404


def test_fact_gaps_preserve_unknowns_and_are_scoped_by_trip(client, db_session):
    first, second = create_trip(client), create_trip(client)
    first_id, second_id = UUID(first["trip_id"]), UUID(second["trip_id"])
    gaps = [record_gap(
        db_session, trip_id, object_type="vendor", object_id="unknown-vendor", field="spiciness",
        reason="unknown", requirement="advisory",
    ) for trip_id in (first_id, first_id, second_id)]
    assert all(gap.target_date is None and gap.job_ref is None and gap.input_ref is None for gap in gaps)
    assert {gap.gap_id for gap in list_open_gaps(db_session, first_id)} == {gap.gap_id for gap in gaps[:2]}
    assert list_open_gaps(db_session, second_id) == [gaps[2]]
    assert read_trip(client, first)["open_fact_gaps"] == 2
    with pytest.raises(WorkspaceError) as error:
        resolve_gap(db_session, second_id, gaps[0].gap_id)
    assert error.value.status_code == 404 and error.value.detail == "fact_gap_not_found"
    with pytest.raises(WorkspaceError):
        resolve_gap(db_session, first_id, uuid4())
    with pytest.raises(ValueError, match="invalid_gap_resolution_status"):
        resolve_gap(db_session, first_id, gaps[0].gap_id, status="open")
    resolve_gap(db_session, first_id, gaps[0].gap_id, status="not_applicable")
    assert gaps[0].resolution is None
    assert list_open_gaps(db_session, first_id) == [gaps[1]]
    assert read_trip(client, first)["open_fact_gaps"] == 1
    assert read_trip(client, second)["open_fact_gaps"] == 1


@pytest.mark.parametrize("values", [{"requirement": "unknown"}, {"status": "ignored"}])
def test_database_rejects_invalid_gap_states(client, db_session, values):
    trip = create_trip(client)
    gap = record_gap(
        db_session, UUID(trip["trip_id"]), object_type="place", object_id="unknown-place", field="opens_at",
        reason="unknown", requirement="blocking",
    )
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(update(FactGap).where(FactGap.gap_id == gap.gap_id).values(**values))
