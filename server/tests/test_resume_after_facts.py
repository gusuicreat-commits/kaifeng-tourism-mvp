from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.providers.schemas import Outcome
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.workspace import service as workspace
from bianliang.workspace.models import FactGap, Trip
from tests.maintenance_helpers import import_records, maintainer, publish, validate
from tests.planning_helpers import enqueue, worker
from tests.s3_helpers import change
from tests.test_maintenance_gaps import TARGET, need_facts, new_session, trip_view
from tests.test_multiday_costs import price
from tests.test_system_lodging import Hotels, hotel, run_job
from tests.test_workspace import OWNER


def resume(client, original, *, key=None, status=201, headers=OWNER):
    response = client.post(f"/api/v2/trips/{original.trip_id}/planning-jobs", headers=headers, json={
        "kind": "resume_after_facts", "idempotency_key": key or uuid4().hex, "resume_of_job_id": str(original.job_id)})
    assert response.status_code == status, response.text
    return response.json()


def test_resume_creates_new_job_freezing_latest_conditions_and_relating_old_task(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    trip = db_session.get(Trip, original.trip_id)
    requirements.patch_requirements(db_session, trip.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
        expected_revision=trip.requirement_revision, changes=[change("party", {"size": 3, "breakdown": None})]))
    trip.progress_version = 2
    db_session.commit()
    key = uuid4().hex
    resumed = resume(client, original, key=key)["job"]
    assert resumed["job_id"] != str(original.job_id) and resumed["kind"] == "resume_after_facts"
    assert resumed["retry_of_job_id"] == str(original.job_id)
    assert resumed["input"]["requirement_revision_no"] == trip.requirement_revision
    assert resumed["input"]["progress_version"] == 2
    assert resume(client, original, key=key, status=200)["job"]["job_id"] == resumed["job_id"]
    new_job = db_session.get(PlanningJob, UUID(resumed["job_id"]))
    frozen = db_session.get(PlanningInputSnapshot, new_job.input_snapshot_id)
    assert frozen.requirement_document["party"]["value"]["size"] == 3
    old_input = db_session.get(PlanningInputSnapshot, original.input_snapshot_id)
    assert old_input.requirement_document["party"]["value"]["size"] == 2
    assert new_job.input_snapshot_id != original.input_snapshot_id
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 2
    assert all(gap.status == "not_applicable" for gap in db_session.scalars(select(FactGap).where(FactGap.job_ref == str(original.job_id))))
    assert worker(planning_sessions).run_once()
    db_session.expire_all()
    assert db_session.get(PlanningJob, new_job.job_id).business_result == "feasible"
    candidate = db_session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == new_job.job_id))
    assert candidate is not None and candidate.status == "confirmable"
    assert db_session.get(Trip, original.trip_id).current_itinerary_version_id is None
    assert db_session.get(PlanningJob, original.job_id).business_result == "need_facts"


def test_resume_preflight_allows_cleared_durations_and_creates_new_job(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    trip = db_session.get(Trip, original.trip_id)
    requirements.patch_requirements(db_session, trip.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
        expected_revision=trip.requirement_revision, changes=[change("visit_durations", {})]))
    db_session.commit()
    resumed = resume(client, original)["job"]
    assert resumed["retry_of_job_id"] == str(original.job_id)
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 2


def test_repaired_multiday_trip_resumes_with_hotel_lookup_and_advisory_ticket_info(
        client, planning_sessions, planning_catalog, maintainer, db_session):
    original = need_facts(planning_sessions)
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    trip = db_session.get(Trip, original.trip_id)
    second = TARGET + timedelta(days=1)
    requirements.patch_requirements(db_session, trip.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
        expected_revision=trip.requirement_revision,
        changes=[change("dates", {"start_date": str(TARGET), "end_date": str(second)})]))
    price(planning_catalog, "adult-park", "place", "park", 5000, audience="adult")
    db_session.commit()

    resumed = resume(client, original)["job"]
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("local", 13000)]}))
    result, candidate = run_job(planning_sessions, hotels, UUID(resumed["job_id"]))
    assert hotels.calls == [(TARGET, second, 2)] and result.business_result == "feasible"
    assert candidate.status == "confirmable" and candidate.days[0]["overnight"]["hotel_id"] == "local"
    assert any(row["reason"] == "party_breakdown_needed" and row["requirement"] == "advisory"
               for row in result.result_ref["needs"])
    assert db_session.get(PlanningJob, original.job_id).business_result == "need_facts"


def test_resume_rechecks_required_conditions(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    trip = db_session.get(Trip, original.trip_id)
    requirements.patch_requirements(db_session, trip.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
        expected_revision=trip.requirement_revision, changes=[change("dates", None, state="unset")]))
    db_session.commit()
    result = resume(client, original, status=422)
    assert result["reasons"][0]["code"] == "missing_key_requirements"
    assert "dates" in result["reasons"][0]["fields"]


def test_resume_uses_new_interests_and_retires_removed_target_gaps(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions, ("show1", "show2"))
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    trip = db_session.get(Trip, original.trip_id)
    workspace.remove_item(db_session, trip.trip_id, OWNER["X-BL-Owner"], "program:show2", trip.basket_revision)
    db_session.commit()
    assert resume(client, original, status=422)["reasons"][0]["code"] == "interests_not_confirmed"
    workspace.confirm_interests(db_session, trip.trip_id, OWNER["X-BL-Owner"], trip.basket_revision)
    db_session.commit()
    created = resume(client, original)["job"]
    assert created["input"]["interest_snapshot_id"] == str(trip.current_interest_snapshot_id)
    gaps = list(db_session.scalars(select(FactGap).where(FactGap.job_ref == str(original.job_id))))
    removed = next(gap for gap in gaps if gap.object_id == "program:show2")
    assert removed.status == "not_applicable" and removed.resolution["superseded_by_job_id"] == created["job_id"]


def test_latest_need_facts_job_controls_counts_and_resume_target(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    with planning_sessions.begin() as session:
        latest = enqueue(session, [], trip_id=original.trip_id)
    assert worker(planning_sessions).run_once()
    db_session.commit()
    view = trip_view(client, original.trip_id)["facts_resume"]
    assert view["job_id"] == str(latest.job_id) and view["open_blocking"] == 1
    assert resume(client, original, status=422)["detail"] == "resume_job_not_latest_need_facts"
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    assert trip_view(client, original.trip_id)["facts_resume"] == {
        "state": "ready", "resolved": 1, "open_blocking": 0, "job_id": str(latest.job_id)}


def test_resume_cannot_read_another_owners_job_or_another_trip(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    resume(client, original, headers={"X-BL-Owner": "other-owner"}, status=404)
    other = client.post("/api/v2/trips", headers=OWNER, json={"city": "kaifeng"}).json()
    response = client.post(f"/api/v2/trips/{other['trip_id']}/planning-jobs", headers=OWNER,
                           json={"kind": "resume_after_facts", "idempotency_key": "bad", "resume_of_job_id": str(original.job_id)})
    assert response.status_code == 422


def test_resume_requires_reference_and_rejects_idempotency_reuse(client, planning_sessions, maintainer):
    original = need_facts(planning_sessions)
    path = f"/api/v2/trips/{original.trip_id}/planning-jobs"
    assert client.post(path, headers=OWNER, json={"kind": "resume_after_facts", "idempotency_key": "x"}).status_code == 422
    response = client.post(path, headers=OWNER, json={"kind": "resume_after_facts", "idempotency_key": original.idempotency_key,
                                                    "resume_of_job_id": str(original.job_id)})
    assert response.status_code == 409 and response.json()["detail"] == "idempotency_key_reused"


def test_cancelled_resume_can_retry_and_replay_its_key(client, planning_sessions, maintainer, db_session):
    original = need_facts(planning_sessions)
    publish(client, validate(client, import_records(client, "show_session", [new_session()])))
    created = resume(client, original)["job"]
    cancelled = client.post(f"/api/v2/planning-jobs/{created['job_id']}/cancel", headers=OWNER)
    assert cancelled.status_code == 200
    key = uuid4().hex
    path = f"/api/v2/planning-jobs/{created['job_id']}/retry"
    retried = client.post(path, headers=OWNER, json={"idempotency_key": key})
    assert retried.status_code == 201, retried.text
    new_job = retried.json()["job"]
    assert new_job["kind"] == "resume_after_facts" and new_job["retry_of_job_id"] == created["job_id"]
    repeated = client.post(path, headers=OWNER, json={"idempotency_key": key})
    assert repeated.status_code == 200 and repeated.json()["job"]["job_id"] == new_job["job_id"]
