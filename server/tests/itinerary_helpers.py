from uuid import uuid4

import pytest
from sqlalchemy import select

from bianliang.itinerary.schemas import ConfirmItinerary
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from tests.planning_helpers import enqueue, worker
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]
BASE = "/api/v2/trips"
SELECTIONS = [("place:park", "must"), ("program:show1", "want"), ("program:show2", "want"), ("vendor:vendor1", "want")]


def generate(sessions, *, trip_id=None, selections=None):
    with sessions.begin() as session:
        job = enqueue(session, selections or SELECTIONS, trip_id=trip_id)
    assert worker(sessions).run_once()
    with sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
        assert candidate is not None and candidate.status == "confirmable"
        return candidate


def confirm_body(candidate, *, key=None, base=None, progress=0):
    return {"candidate_id": str(candidate.candidate_id), "idempotency_key": key or uuid4().hex,
            "expected_base_itinerary_version_id": str(base) if base else None, "expected_progress_version": progress}


def frozen_body(session, candidate, *, key=None):
    snapshot = session.get(PlanningInputSnapshot, candidate.input_snapshot_id)
    return ConfirmItinerary(**confirm_body(candidate, key=key, base=snapshot.base_itinerary_version_id,
                                          progress=snapshot.progress_version))


def confirm(client, candidate, *, status=201, **kwargs):
    response = client.post(f"{BASE}/{candidate.trip_id}/itinerary/confirm", headers=OWNER, json=confirm_body(candidate, **kwargs))
    assert response.status_code == status, response.text
    return response.json()


def lifecycle(client, trip_id, action, *, key=None, status=200):
    response = client.post(f"{BASE}/{trip_id}/lifecycle", headers=OWNER,
                           json={"action": action, "idempotency_key": key or uuid4().hex})
    assert response.status_code == status, response.text
    return response.json()


def event_body(activity_id, kind="arrived", *, version=0, key=None, **kwargs):
    return {"activity_id": activity_id, "kind": kind, "occurred_at": "2026-11-17T09:00:00+08:00",
            "expected_progress_version": version, "idempotency_key": key or uuid4().hex,
            "provenance": {"channel": "card"}, **kwargs}


def post_event(client, candidate, activity_id=None, kind="arrived", *, status=201, **kwargs):
    activity_id = activity_id or candidate.day["activities"][0]["activity_id"]
    response = client.post(f"{BASE}/{candidate.trip_id}/progress-events", headers=OWNER,
                           json=event_body(activity_id, kind, **kwargs))
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def s6_candidate(planning_sessions, db_session):
    candidate = generate(planning_sessions)
    db_session.commit()
    db_session.expire_all()
    return candidate


@pytest.fixture
def confirmed_candidate(client, s6_candidate):
    confirm(client, s6_candidate)
    return s6_candidate


@pytest.fixture
def active_candidate(client, confirmed_candidate):
    lifecycle(client, confirmed_candidate.trip_id, "start")
    return confirmed_candidate
