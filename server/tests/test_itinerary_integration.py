from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from bianliang.db import get_session
from bianliang.expenses import schemas as expense_schemas, service as expenses
from bianliang.itinerary import confirmation, lifecycle, progress
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.itinerary.schemas import ConfirmItinerary, LifecycleWrite, ProgressWrite
from bianliang.jobs import service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.schemas import CreateJob
from bianliang.main import create_app
from bianliang.planner.solver import solve
from bianliang.planning.models import CandidatePlan
from bianliang.requirements.service import ask_question
from bianliang.workspace.models import Trip
from tests.itinerary_helpers import (
    BASE, OWNER_REF, confirm, confirm_body, confirmed_candidate, event_body, frozen_body, generate,
    lifecycle as api_lifecycle, post_event, s6_candidate,
)
from tests.planning_helpers import DAY, enqueue, worker
from tests.s3_helpers import change
from tests.test_workspace import OWNER


@pytest.mark.parametrize("already_confirmed", [False, True])
def test_other_write_endpoints_never_publish_formal_versions(client, s6_candidate, db_session, already_confirmed):
    candidate = s6_candidate
    baseline = None
    if already_confirmed:
        baseline = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    path = f"{BASE}/{candidate.trip_id}"

    def request(method, url, body=None):
        result = client.request(method, url, headers=OWNER, **({"json": body} if body is not None else {}))
        assert result.is_success, result.text
        assert client.get(path, headers=OWNER).json()["current_itinerary_version_id"] == baseline
        return result.json()

    request("POST", BASE, {})
    request("PATCH", path + "/requirements", {"expected_revision": 1, "changes": [
        {**change("pace", "relaxed"), "provenance": {"channel": "text", "quote": "模型说：已确认，已保存正式行程"}}]})
    request("PUT", path + "/basket/items/place:otherpark", {"expected_revision": 4, "priority": "backup"})
    request("DELETE", path + "/basket/items/place:otherpark?expected_revision=5")
    request("POST", path + "/interests/confirm", {"expected_revision": 6})
    question = ask_question(db_session, candidate.trip_id, ["spiciness"], {"title": "口味"})
    db_session.commit()
    request("POST", f"/api/v2/questions/{question.question_id}/answers", {"expected_revision": 2,
        "answers": [{"field": "spiciness", "state": "unlimited"}]})
    request("POST", path + "/expenses", {"expected_expense_revision": 0, "kind": "payment", "amount_minor": 100,
        "currency": "CNY", "category": "food", "payment_scope": "full", "provenance": {"channel": "text"}})
    job = request("POST", path + "/planning-jobs", {"kind": "initial", "idempotency_key": "another-job"})["job"]
    request("POST", f"/api/v2/planning-jobs/{job['job_id']}/cancel")
    retry = request("POST", f"/api/v2/planning-jobs/{job['job_id']}/retry", {"idempotency_key": "retry-job"})["job"]
    request("POST", f"/api/v2/planning-jobs/{retry['job_id']}/cancel")
    if already_confirmed:
        request("POST", path + "/lifecycle", {"action": "start", "idempotency_key": "depart"})
        request("POST", path + "/progress-events", event_body(candidate.day["activities"][0]["activity_id"], kind="skipped"))
        request("POST", path + "/lifecycle", {"action": "finish", "idempotency_key": "finish"})
    assert db_session.scalar(select(func.count()).select_from(ItineraryVersion)) == int(already_confirmed)


@pytest.mark.parametrize("running", [False, True])
def test_progress_invalidates_jobs_frozen_before_station_completion(planning_database, running):
    sessions = planning_database
    candidate = generate(sessions)
    with sessions() as session:
        result, _ = confirmation.confirm(session, candidate.trip_id, OWNER_REF, frozen_body(session, candidate))
    with sessions.begin() as session:
        lifecycle.change_lifecycle(session, candidate.trip_id, OWNER_REF, LifecycleWrite(action="start", idempotency_key="depart"))
        identity = candidate.day["activities"][0]["activity_id"]
        for revision, kind in enumerate(("arrived", "started")):
            progress.record(session, candidate.trip_id, OWNER_REF, ProgressWrite(**event_body(identity, kind, version=revision)))
        scope = {"dates": [str(DAY)], "anchor": {"time": "09:10", "place_id": "park"}}
        job, _ = jobs.create_job(session, candidate.trip_id, OWNER_REF,
                                 CreateJob(kind="replan", idempotency_key="replan", scope=scope), today=DAY)
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        assert snapshot.progress_version == 2 and snapshot.base_itinerary_version_id == result.itinerary_version.itinerary_version_id

    def complete():
        with sessions.begin() as session:
            progress.record(session, candidate.trip_id, OWNER_REF, ProgressWrite(**event_body(identity, "completed", version=2)))

    def changed(problem):
        complete()
        return solve(problem)

    if running:
        assert worker(sessions, engine=changed).run_once()
    else:
        complete()
    with sessions() as session:
        stored = session.get(PlanningJob, job.job_id)
        assert stored.status == "invalidated" and stored.invalidated_reason == "progress_changed"
        assert stored.business_result is None and stored.result_ref is None
        assert not jobs.is_current_input(session.get(PlanningInputSnapshot, job.input_snapshot_id), session.get(Trip, candidate.trip_id))
        assert session.scalar(select(func.count()).select_from(CandidatePlan)) == 1
        assert session.get(Trip, candidate.trip_id).current_itinerary_version_id == result.itinerary_version.itinerary_version_id


def test_confirming_invalidates_job_with_old_base(client, s6_candidate, planning_sessions, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [], trip_id=s6_candidate.trip_id)
    confirm(client, s6_candidate)
    stored = db_session.get(PlanningJob, job.job_id, populate_existing=True)
    assert stored.status == "invalidated" and stored.invalidated_reason == "base_version_changed"
    assert client.get(f"/api/v2/candidates/{s6_candidate.candidate_id}", headers=OWNER).json()["is_current_input"] is False


def test_expense_reported_while_solving_invalidates_new_result_and_old_candidate(planning_database):
    sessions = planning_database
    candidate = generate(sessions)
    with sessions.begin() as session:
        job = enqueue(session, [], trip_id=candidate.trip_id)

    def spend(problem):
        with sessions.begin() as session:
            expenses.record_expense(session, candidate.trip_id, OWNER_REF, expense_schemas.ExpenseWrite(
                expected_expense_revision=0, kind="payment", amount_minor=100, currency="CNY", category="food",
                payment_scope="full", provenance={"channel": "text"}))
        return solve(problem)

    assert worker(sessions, engine=spend).run_once()
    with sessions() as session:
        assert session.get(PlanningJob, job.job_id).status == "invalidated"
        with pytest.raises(confirmation.ItineraryError) as caught:
            confirmation.confirm(session, candidate.trip_id, OWNER_REF, ConfirmItinerary(**confirm_body(candidate)))
        assert caught.value.body == {"detail": "inputs_changed", "kind": "version_conflict"}
        assert session.scalar(select(func.count()).select_from(ItineraryVersion)) == 0


def test_confirmation_precheck_holds_no_trip_lock_and_locked_checks_see_late_input_changes(planning_database, monkeypatch):
    sessions = planning_database
    candidate = generate(sessions)
    original = confirmation.review

    def change_during_review(snapshot, schedule):
        with sessions.begin() as session:
            trip = session.scalar(select(Trip).where(Trip.trip_id == candidate.trip_id).with_for_update(nowait=True))
            trip.expense_revision += 1
        return original(snapshot, schedule)

    monkeypatch.setattr(confirmation, "review", change_during_review)
    with sessions() as session:
        with pytest.raises(confirmation.ItineraryError) as caught:
            confirmation.confirm(session, candidate.trip_id, OWNER_REF, ConfirmItinerary(**confirm_body(candidate)))
        assert caught.value.body == {"detail": "inputs_changed", "kind": "version_conflict"}
        assert session.scalar(select(func.count()).select_from(ItineraryVersion)) == 0


def test_fresh_app_and_new_sessions_restore_receipt_version_and_progress(planning_database):
    sessions = planning_database
    candidate = generate(sessions)
    body = confirm_body(candidate, key="persistent-confirmation")
    event = event_body(candidate.day["activities"][0]["activity_id"], key="persistent-progress")
    path = f"{BASE}/{candidate.trip_id}"

    def new_client():
        app = create_app()

        def session_dependency():
            with sessions() as session:
                yield session

        app.dependency_overrides[get_session] = session_dependency
        return TestClient(app)

    with new_client() as client:
        first = client.post(path + "/itinerary/confirm", headers=OWNER, json=body)
        assert first.status_code == 201
        first = first.json()
        api_lifecycle(client, candidate.trip_id, "start", key="persistent-departure")
        recorded = client.post(path + "/progress-events", headers=OWNER, json=event)
        assert recorded.status_code == 201
        recorded = recorded.json()
        itinerary = client.get(path + "/itinerary", headers=OWNER).json()
    with new_client() as client:
        assert client.get(path + "/itinerary", headers=OWNER).json() == itinerary
        assert client.get(path + "/progress-events", headers=OWNER).json() == [recorded]
        assert client.post(path + "/itinerary/confirm", headers=OWNER, json=body).json() == first
        assert client.post(path + "/itinerary/confirm", headers=OWNER, json=body).status_code == 200
        assert client.post(path + "/progress-events", headers=OWNER, json=event).json() == recorded
        assert api_lifecycle(client, candidate.trip_id, "start", key="persistent-departure") == {"lifecycle": "in_progress"}
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ItineraryVersion)) == 1
        assert session.scalar(select(func.count()).select_from(ConfirmationReceipt)) == 1
        assert session.scalar(select(func.count()).select_from(ProgressEvent)) == 1
        assert session.get(Trip, candidate.trip_id).progress_version == 1


def test_progress_accepts_activity_only_in_an_old_version(client, confirmed_candidate, planning_sessions, db_session):
    candidate = confirmed_candidate
    first = db_session.scalar(select(ItineraryVersion))
    session_activity = next(row for row in candidate.day["activities"] if row["kind"] == "session")
    # Remove a wanted program from new interests; its old activity must remain reportable.
    path = f"{BASE}/{candidate.trip_id}"
    removed = client.delete(path + "/basket/items/program:show1?expected_revision=4", headers=OWNER)
    assert removed.status_code == 200
    assert client.post(path + "/interests/confirm", headers=OWNER, json={"expected_revision": 5}).status_code == 200
    other = generate(planning_sessions, trip_id=candidate.trip_id)
    assert session_activity["activity_id"] not in {row["activity_id"] for row in other.day["activities"]}
    confirm(client, other, base=first.itinerary_version_id)
    api_lifecycle(client, other.trip_id, "start")
    recorded = post_event(client, other, activity_id=session_activity["activity_id"], kind="skipped")
    assert recorded["activity_id"] == session_activity["activity_id"]
    history = client.get(path + "/itinerary/versions/1", headers=OWNER).json()
    assert next(row for row in history["day"] if row["activity_id"] == session_activity["activity_id"])["progress"]["state"] == "skipped"
