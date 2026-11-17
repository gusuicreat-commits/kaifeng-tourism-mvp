from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.jobs.models import JobEvent, PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import transition
from bianliang.requirements.service import ask_question, current_document
from bianliang.workspace.models import Trip
from tests.jobs_helpers import JOBS, create_job, job_row, ready_job, ready_trip  # noqa: F401
from tests.s3_helpers import change, expense, patch
from tests.test_workspace import BASE, OWNER, confirm, create_trip, put_item, read_trip


def test_prerequisites_report_all_reasons_and_do_not_freeze_partial_inputs(client, db_session):
    trip = create_trip(client)
    response = client.post(f"{BASE}/{trip['trip_id']}/planning-jobs", headers=OWNER,
                           json={"kind": "initial", "idempotency_key": "first"})
    assert response.status_code == 422
    assert response.json() == {"detail": "planning_prerequisites_failed", "reasons": [
        {"code": "interests_not_confirmed"}, {"code": "missing_key_requirements", "fields": [
            "dates", "day_windows", "start_point", "end_point", "party", "transport_modes", "meal_authorizations", "budget",
        ]},
    ]}
    assert db_session.scalar(select(func.count()).select_from(PlanningInputSnapshot)) == 0
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 0


@pytest.mark.parametrize("kind", ["alternative", "replan", "resume_after_facts", "unknown_kind"])
def test_only_initial_kind_is_open(client, ready_trip, kind):
    response = client.post(f"{BASE}/{ready_trip['trip_id']}/planning-jobs", headers=OWNER,
                           json={"kind": kind, "idempotency_key": kind})
    assert response.status_code == 422 and response.json() == {"detail": "kind_not_supported_yet"}


@pytest.mark.parametrize("body", [{}, {"kind": "initial"}, {"kind": "initial", "idempotency_key": ""},
    {"kind": "initial", "idempotency_key": 2}, {"kind": "initial", "idempotency_key": "a", "owner_ref": "other"}])
def test_creation_envelope_is_validated(client, ready_trip, body):
    response = client.post(f"{BASE}/{ready_trip['trip_id']}/planning-jobs", headers=OWNER, json=body)
    assert response.status_code == 422


def test_frozen_document_idempotency_and_same_input_deduplication(client, ready_trip, db_session):
    job = create_job(client, ready_trip, scope={"days": [1]}, objective="balanced")
    assert job["status"] == "queued" and job["attempt"] == 0
    assert job["business_result"] is None and job["result_ref"] is None and job["error"] is None
    assert job["is_current_input"] is True and job["cancel_requested"] is False
    assert job["events"][0]["from_status"] is None and job["events"][0]["to_status"] == "queued"
    snapshot = db_session.get(PlanningInputSnapshot, UUID(job["input"]["input_snapshot_id"]))
    trip = db_session.get(Trip, UUID(ready_trip["trip_id"]))
    assert snapshot.requirement_document == current_document(db_session, trip)
    assert snapshot.requirement_document["start_point"]["value"]["place_id"] is None
    assert snapshot.requirement_document["pace"]["state"] == "unset"
    assert snapshot.fact_snapshot == {} and snapshot.progress_version == 0
    assert snapshot.base_itinerary_version_id == trip.current_itinerary_version_id
    stored = job_row(db_session, job)
    assert stored.scope == {"days": [1]} and stored.objective == "balanced"
    assert create_job(client, ready_trip, status=200) == job
    assert create_job(client, ready_trip, key="another", status=200) == job
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1
    assert db_session.scalar(select(func.count()).select_from(PlanningInputSnapshot)) == 1
    assert read_trip(client, ready_trip)["latest_job"] == {
        "job_id": job["job_id"], "status": "queued", "business_result": None, "is_current_input": True,
    }


def test_idempotency_precedes_later_prerequisite_failures(client, ready_trip, ready_job):
    patch(client, ready_trip, [change("party", state="unset")])
    returned = create_job(client, ready_trip, status=200)
    assert returned["job_id"] == ready_job["job_id"] and returned["status"] == "invalidated"


def test_changed_requirements_invalidate_old_job_and_new_job_freezes_new_versions(client, ready_trip, ready_job, db_session):
    patch(client, ready_trip, [change("party", {"size": 3})])
    old = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert old["status"] == "invalidated" and not old["is_current_input"]
    assert old["invalidated_reason"] == "inputs_changed"
    new = create_job(client, ready_trip, key="second")
    assert new["job_id"] != old["job_id"] and new["input"]["requirement_revision_no"] == 2
    original = db_session.get(PlanningInputSnapshot, UUID(old["input"]["input_snapshot_id"]))
    assert original.requirement_document["party"]["value"]["size"] == 2


def test_basket_edits_do_not_invalidate_until_interest_confirmation(client, ready_trip, ready_job):
    trip = put_item(client, read_trip(client, ready_trip), "food:f1")
    old = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert old["status"] == "queued" and old["is_current_input"]
    response = client.post(f"{BASE}/{trip['trip_id']}/planning-jobs", headers=OWNER,
                           json={"kind": "initial", "idempotency_key": "second"})
    assert response.status_code == 422
    assert response.json()["reasons"] == [{"code": "interests_not_confirmed"}]
    confirm(client, trip)
    old = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert old["status"] == "invalidated" and not old["is_current_input"]
    new = create_job(client, trip, key="third")
    assert new["input"]["interest_snapshot_id"] != old["input"]["interest_snapshot_id"]


def test_noop_writes_and_repeat_confirmation_do_not_invalidate(client, ready_trip, ready_job):
    patch(client, ready_trip, [change("party", {"size": 2})])
    confirm(client, ready_trip)
    view = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert view == ready_job


def test_expense_write_invalidates_and_freezes_latest_expense_version(client, ready_trip, ready_job):
    expense(client, ready_trip)
    old = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert old["status"] == "invalidated" and not old["is_current_input"]
    new = create_job(client, ready_trip, key="second")
    assert new["input"]["expense_revision"] == 1


def test_card_answer_invalidates_in_same_transaction(client, ready_trip, ready_job, db_session):
    trip = db_session.get(Trip, UUID(ready_trip["trip_id"]))
    question = ask_question(db_session, trip.trip_id, ["pace"], {"type": "pace"})
    response = client.post(f"/api/v2/questions/{question.question_id}/answers", headers=OWNER,
                           json={"expected_revision": 1, "answers": [{"field": "pace", "state": "value", "value": "relaxed"}]})
    assert response.status_code == 200, response.text
    view = client.get(f"{JOBS}/{ready_job['job_id']}", headers=OWNER).json()
    assert view["status"] == "invalidated" and not view["is_current_input"]


@pytest.mark.parametrize("status", ["queued", "preparing", "solving", "reviewing", "succeeded", "failed", "cancelled", "invalidated"])
def test_cancellation_for_queued_running_and_terminal_jobs(client, ready_job, db_session, status):
    job = job_row(db_session, ready_job)
    for stage in ("preparing", "solving", "reviewing"):
        if status == job.status:
            break
        if status in {"failed", "cancelled", "invalidated"}:
            break
        transition(job, stage)
    if status in {"succeeded", "failed", "cancelled", "invalidated"}:
        transition(job, status)
    db_session.flush()
    before = client.get(f"{JOBS}/{job.job_id}", headers=OWNER).json()
    response = client.post(f"{JOBS}/{job.job_id}/cancel", headers=OWNER)
    assert response.status_code == (202 if status in {"preparing", "solving", "reviewing"} else 200)
    result = response.json()["job"]
    if status in {"succeeded", "failed", "cancelled", "invalidated"}:
        assert result == before
    elif status == "queued":
        assert result["status"] == "cancelled" and result["cancel_requested"]
    else:
        assert result["status"] == status and result["cancel_requested"]
        assert len(result["events"]) == len(before["events"])
    repeated = client.post(f"{JOBS}/{job.job_id}/cancel", headers=OWNER)
    assert repeated.json()["job"] == result


@pytest.mark.parametrize("status", ["failed", "cancelled", "invalidated"])
def test_retry_freezes_latest_inputs_and_keeps_original_unchanged(client, ready_trip, ready_job, db_session, status):
    original = job_row(db_session, ready_job)
    transition(original, status)
    db_session.flush()
    before = client.get(f"{JOBS}/{original.job_id}", headers=OWNER).json()
    patch(client, ready_trip, [change("party", {"size": 4})])
    expense(client, ready_trip)
    response = client.post(f"{JOBS}/{original.job_id}/retry", headers=OWNER, json={"idempotency_key": "retry"})
    assert response.status_code == 201, response.text
    retry = response.json()["job"]
    assert retry["retry_of_job_id"] == str(original.job_id) and retry["attempt"] == 0
    assert retry["input"]["requirement_revision_no"] == 2 and retry["input"]["expense_revision"] == 1
    assert retry["input"]["input_snapshot_id"] != str(original.input_snapshot_id)
    returned = client.get(f"{JOBS}/{original.job_id}", headers=OWNER).json()
    assert {**returned, "is_current_input": True} == before
    repeated = client.post(f"{JOBS}/{original.job_id}/retry", headers=OWNER, json={"idempotency_key": "retry"})
    assert repeated.status_code == 200 and repeated.json()["job"] == retry


@pytest.mark.parametrize("status", ["queued", "preparing", "solving", "reviewing", "succeeded"])
def test_active_and_successful_jobs_cannot_be_retried(client, ready_job, db_session, status):
    job = job_row(db_session, ready_job)
    for stage in ("preparing", "solving", "reviewing", "succeeded"):
        if job.status == status:
            break
        transition(job, stage)
    db_session.flush()
    response = client.post(f"{JOBS}/{job.job_id}/retry", headers=OWNER, json={"idempotency_key": "retry"})
    assert response.status_code == 409 and response.json() == {"detail": "job_not_retryable"}


def test_retry_rechecks_missing_inputs(client, ready_trip, ready_job):
    client.post(f"{JOBS}/{ready_job['job_id']}/cancel", headers=OWNER)
    patch(client, ready_trip, [change("party", state="unset")])
    response = client.post(f"{JOBS}/{ready_job['job_id']}/retry", headers=OWNER, json={"idempotency_key": "retry"})
    assert response.status_code == 422
    assert response.json()["reasons"] == [{"code": "missing_key_requirements", "fields": ["party"]}]


@pytest.mark.parametrize("result", ["need_user_info", "need_facts", "proven_conflict", "feasible", "not_found_yet"])
def test_only_unfinished_calculation_can_retry_a_successful_job(client, ready_job, db_session, result):
    original = job_row(db_session, ready_job)
    for stage in ("preparing", "solving", "reviewing"):
        transition(original, stage)
    transition(original, "succeeded", business_result=result, result_ref={"stop_reason": "time_limit"})
    db_session.flush()
    before = client.get(f"{JOBS}/{original.job_id}", headers=OWNER).json()
    response = client.post(f"{JOBS}/{original.job_id}/retry", headers=OWNER, json={"idempotency_key": "retry-limited"})
    if result != "not_found_yet":
        assert response.status_code == 409
        return
    assert response.status_code == 201, response.text
    retry = response.json()["job"]
    assert retry["retry_of_job_id"] == str(original.job_id)
    assert retry["input"]["input_snapshot_id"] != str(original.input_snapshot_id)
    assert client.get(f"{JOBS}/{original.job_id}", headers=OWNER).json() == before
    repeated = client.post(f"{JOBS}/{original.job_id}/retry", headers=OWNER, json={"idempotency_key": "retry-limited"})
    assert repeated.status_code == 200 and repeated.json()["job"] == retry


@pytest.mark.parametrize("missing", [False, True])
def test_job_owner_is_required_and_other_owners_are_hidden(client, ready_job, missing):
    job_id = str(uuid4()) if missing else ready_job["job_id"]
    for method, path, body in [("GET", f"{JOBS}/{job_id}", None), ("POST", f"{JOBS}/{job_id}/cancel", None),
                                ("POST", f"{JOBS}/{job_id}/retry", {"idempotency_key": "retry"})]:
        kwargs = {"json": body} if body else {}
        response = client.request(method, path, headers={"X-BL-Owner": "other"}, **kwargs)
        assert response.status_code == 404 and response.json() == {"detail": "job_not_found"}
        for headers in ({}, {"X-BL-Owner": " "}):
            response = client.request(method, path, headers=headers, **kwargs)
            assert response.status_code == 401 and response.json() == {"detail": "owner_required"}


def test_creation_hides_other_trip_owners(client, ready_trip):
    response = client.post(f"{BASE}/{ready_trip['trip_id']}/planning-jobs", headers={"X-BL-Owner": "other"},
                           json={"kind": "initial", "idempotency_key": "first"})
    assert response.status_code == 404 and response.json() == {"detail": "trip_not_found"}


def test_get_returns_only_last_twenty_events_and_never_creates_work(client, ready_job, db_session):
    job = job_row(db_session, ready_job)
    for _ in range(12):
        transition(job, "preparing")
        transition(job, "queued", reason="retryable_error")
    db_session.flush()
    all_events = list(db_session.scalars(select(JobEvent).where(JobEvent.job_id == job.job_id).order_by(JobEvent.event_id)))
    for _ in range(2):
        view = client.get(f"{JOBS}/{job.job_id}", headers=OWNER).json()
        assert [event["event_id"] for event in view["events"]] == [event.event_id for event in all_events[-20:]]
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1
    assert db_session.scalar(select(func.count()).select_from(JobEvent)) == 25
