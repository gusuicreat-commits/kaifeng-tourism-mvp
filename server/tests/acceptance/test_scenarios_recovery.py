from datetime import datetime, timedelta
import logging
import signal
from threading import Event, Thread
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.jobs.models import JobEvent, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.models import Trip
from tests.acceptance.conftest import eventually
from tests.itinerary_helpers import event_body
from tests.planning_helpers import PlanningCatalog, ZONE, at, document, enqueue, worker
from tests.s3_helpers import change
from tests.test_workspace import OWNER


def test_sigkill_api_and_worker_restore_job_candidate_version_receipt_and_progress(processes, planning_database):
    day = datetime.now(ZONE).date() + timedelta(days=1)
    with planning_database.begin() as session:
        catalog = PlanningCatalog(session)
        catalog.opening("park", day=day)
        catalog.show_session("show1", "10:00", "10:30", day=day)
        catalog.show_session("show2", "11:00", "11:30", day=day, stage="stage2")
    api, background = processes.api(), processes.worker()
    with processes.client() as client:
        response = client.post("/api/v2/trips", headers=OWNER, json={})
        assert response.status_code == 201, response.text
        trip_id = response.json()["trip_id"]
        path = f"/api/v2/trips/{trip_id}"
        for revision, item in enumerate(("place:park", "program:show1", "program:show2")):
            response = client.put(path + f"/basket/items/{item}", headers=OWNER,
                                  json={"expected_revision": revision, "priority": "must"})
            assert response.status_code == 200, response.text
        assert client.post(path + "/interests/confirm", headers=OWNER, json={"expected_revision": 3}).status_code == 200
        doc = document(dates={"start_date": str(day), "end_date": str(day)})
        changes = [change(name, row["value"], state=row["state"], strength=row["strength"])
                   for name, row in doc.items() if row["state"] != "unset"]
        response = client.patch(path + "/requirements", headers=OWNER,
                                json={"expected_revision": 0, "changes": changes})
        assert response.status_code == 200, response.text
        response = client.post(path + "/planning-jobs", headers=OWNER,
                               json={"kind": "initial", "idempotency_key": "restart-job"})
        assert response.status_code == 201, response.text
        job_path = f"/api/v2/planning-jobs/{response.json()['job']['job_id']}"

        def completed():
            assert background.poll() is None, processes.log_for(background)
            job = client.get(job_path, headers=OWNER).json()
            assert job["status"] not in ("failed", "cancelled", "invalidated"), job
            return job if job["status"] == "succeeded" else None

        job = eventually(completed)
        assert job["business_result"] == "feasible"
        candidate_id = job["result_ref"]["candidate_id"]
        candidate_path = f"/api/v2/candidates/{candidate_id}"
        candidate = client.get(candidate_path, headers=OWNER).json()
        assert candidate["confirmable"]
        confirmation = {"candidate_id": candidate_id, "idempotency_key": "restart-confirm",
                        "expected_base_itinerary_version_id": None, "expected_progress_version": 0}
        response = client.post(path + "/itinerary/confirm", headers=OWNER, json=confirmation)
        assert response.status_code == 201, response.text
        receipt = response.json()
        assert client.post(path + "/lifecycle", headers=OWNER,
                           json={"action": "start", "idempotency_key": "restart-start"}).status_code == 200
        progress_body = event_body(candidate["day"]["activities"][0]["activity_id"], key="restart-progress",
                                   occurred_at=at("09:00", day).isoformat())
        assert client.post(path + "/progress-events", headers=OWNER, json=progress_body).status_code == 201
        paths = [path, job_path, candidate_path, path + "/itinerary", path + "/progress-events"]
        before = {url: client.get(url, headers=OWNER).json() for url in paths}
    processes.kill(api)
    processes.kill(background)
    restarted_api, restarted_worker = processes.api(), processes.worker()
    assert api.pid != restarted_api.pid and background.pid != restarted_worker.pid
    with processes.client() as client:
        assert {url: client.get(url, headers=OWNER).json() for url in paths} == before
        replay = client.post(path + "/itinerary/confirm", headers=OWNER, json=confirmation)
        assert replay.status_code == 200 and replay.json() == receipt
        replay = client.post(path + "/progress-events", headers=OWNER, json=progress_body)
        assert replay.status_code == 200 and replay.json() == before[path + "/progress-events"][0]
    with planning_database() as session:
        for model in (PlanningJob, CandidatePlan, ItineraryVersion, ConfirmationReceipt, ProgressEvent):
            assert session.scalar(select(func.count()).select_from(model)) == 1
        trip = session.get(Trip, UUID(trip_id))
        assert str(trip.current_itinerary_version_id) == receipt["itinerary_version"]["itinerary_version_id"]
        assert trip.progress_version == 1


def test_sigkill_during_handler_is_reclaimed_after_real_lease_expiry_once(processes, planning_database, tmp_path):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    marker = tmp_path / "engine-entered"
    first = processes.worker(block=marker, lease=2)

    def entered():
        assert first.poll() is None, processes.log_for(first)
        return marker.exists()

    eventually(entered)
    with sessions() as session:
        row = session.get(PlanningJob, job.job_id)
        assert row.status == "solving" and row.attempt == 1
        deadline, owner = row.lease_expires_at, row.lease_owner
    processes.kill(first)
    assert first.returncode == -signal.SIGKILL
    second = processes.worker(lease=2)

    def recovered():
        assert second.poll() is None, processes.log_for(second)
        with sessions() as session:
            row = session.get(PlanningJob, job.job_id)
            candidates = list(session.scalars(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)))
            now = session.scalar(select(func.clock_timestamp()))
            if now < deadline:
                assert row.attempt == 1 and not candidates
            if row.status != "succeeded":
                assert row.status in ("solving", "preparing", "reviewing", "queued"), row.error
                return False
            assert now >= deadline and row.attempt == 2 and row.business_result == "feasible"
            assert len(candidates) == 1 and candidates[0].status == "confirmable"
            reclaimed = session.scalar(select(JobEvent).where(JobEvent.job_id == job.job_id,
                                       JobEvent.detail["reason"].astext == "lease_expired"))
            assert reclaimed and reclaimed.detail["previous_owner"] == owner
            return True

    eventually(recovered)


def test_worker_poll_recovers_after_one_database_error_without_losing_job(planning_database, caplog):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    background = worker(sessions, poll_seconds=.01)
    original = background.run_once
    failures, completed = [], Event()

    def interrupted_once():
        if not failures:
            failures.append(True)
            raise OperationalError("SELECT 1", {}, RuntimeError("injected temporary disconnect"))
        worked = original(job_id=job.job_id)
        completed.set()
        background.request_stop()
        return worked

    background.run_once = interrupted_once
    with caplog.at_level(logging.ERROR, logger="bianliang.jobs.worker"):
        thread = Thread(target=background.run, daemon=True)
        thread.start()
        try:
            assert completed.wait(20), "Worker did not return to polling after the database failure"
        finally:
            background.request_stop()
            thread.join(timeout=5)
    assert not thread.is_alive()
    assert sum("Job database operation failed" in record.message for record in caplog.records) == 1
    with sessions() as session:
        saved = session.get(PlanningJob, job.job_id)
        assert saved.status == "succeeded" and saved.attempt == 1 and saved.business_result == "feasible"
        assert session.scalar(select(func.count()).select_from(CandidatePlan)) == 1
