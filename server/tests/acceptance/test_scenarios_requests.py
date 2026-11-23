from copy import deepcopy
from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ModelError
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.jobs.models import PlanningJob
from bianliang.planner.solver import solve
from bianliang.requirements.models import RequirementRevision
from bianliang.requirements.service import current_document
from bianliang.workflow.models import AgentTurn, ChangeProposal
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.assistant_helpers import accept, interest, req, send
from tests.itinerary_helpers import confirm, confirm_body, event_body, s6_candidate
from tests.planning_helpers import worker
from tests.s3_helpers import change
from tests.test_workspace import OWNER


@pytest.mark.parametrize("when", ["queued", "running", "succeeded", "failed", "invalidated", "cancelled"])
def test_cancellation_at_each_phase_keeps_formal_and_accepted_conditions(
        client, s6_candidate, planning_sessions, db_session, when):
    candidate = s6_candidate
    version = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    path = f"/api/v2/trips/{candidate.trip_id}"
    response = client.patch(path + "/requirements", headers=OWNER, json={"expected_revision": 1,
        "changes": [change("spiciness", {"max": "none"}, strength="hard")]})
    assert response.status_code == 200, response.text
    result, _ = send(client, {"requirement_changes": [req("spiciness", {"max": "hot"}, "可以吃辣", strength="hard")]},
                     text="可以吃辣", trip=candidate.trip_id)
    assert result["proposals"][0]["kind"] == "relax_requirement"
    accepted = accept(client, result["proposals"][0], key="accept-spiciness")
    assert accepted["requirement_revision"] == 3
    response = client.post(path + "/planning-jobs", headers=OWNER,
                           json={"kind": "initial", "idempotency_key": "cancellation-target"})
    assert response.status_code == 201, response.text
    job_id = response.json()["job"]["job_id"]
    job_path = f"/api/v2/planning-jobs/{job_id}"
    during = []

    def engine(problem):
        if when in ("running", "cancelled"):
            response = client.post(job_path + "/cancel", headers=OWNER)
            assert response.status_code == 202, response.text
            during.append(response.json()["job"])
        elif when == "failed":
            raise RuntimeError("injected engine failure")
        elif when == "invalidated":
            assert client.patch(path + "/requirements", headers=OWNER,
                json={"expected_revision": 3, "changes": [change("pace", "relaxed")]}).status_code == 200
        return solve(problem)

    if when != "queued":
        assert worker(planning_sessions, engine=engine).run_once(job_id=UUID(job_id))
    before = client.get(job_path, headers=OWNER).json()
    if when == "running":
        assert during[0]["status"] == "solving" and during[0]["cancel_requested"]
    expected = "cancelled" if when in ("queued", "running", "cancelled") else when
    response = client.post(job_path + "/cancel", headers=OWNER)
    assert response.status_code == 200 and response.json()["job"]["status"] == expected
    if when != "queued":
        assert response.json()["job"] == before
    assert client.post(job_path + "/cancel", headers=OWNER).json() == response.json()
    trip = db_session.get(Trip, candidate.trip_id, populate_existing=True)
    assert str(trip.current_itinerary_version_id) == version
    assert current_document(db_session, trip)["spiciness"]["value"] == {"max": "hot"}
    proposal = db_session.get(ChangeProposal, UUID(result["proposals"][0]["proposal_id"]))
    assert proposal.status == "accepted" and proposal.receipt["response"] == accepted
    assert db_session.scalar(select(func.count()).select_from(ItineraryVersion)) == 1


def test_all_idempotent_entry_points_replay_original_results(client, s6_candidate, db_session):
    candidate = s6_candidate
    path = f"/api/v2/trips/{candidate.trip_id}"

    def replay(url, body, *, first_status):
        first = client.post(url, headers=OWNER, json=body)
        assert first.status_code == first_status, first.text
        for _ in range(2):
            repeated = client.post(url, headers=OWNER, json=body)
            assert repeated.status_code == 200 and repeated.json() == first.json()
        return first.json()

    job = replay(path + "/planning-jobs", {"kind": "initial", "idempotency_key": "repeat-job"}, first_status=201)["job"]
    job_path = f"/api/v2/planning-jobs/{job['job_id']}"
    assert client.post(job_path + "/cancel", headers=OWNER).status_code == 200
    retry = replay(job_path + "/retry", {"idempotency_key": "repeat-retry"}, first_status=201)["job"]
    assert retry["retry_of_job_id"] == job["job_id"]
    assert client.post(f"/api/v2/planning-jobs/{retry['job_id']}/cancel", headers=OWNER).status_code == 200
    receipt = replay(path + "/itinerary/confirm", confirm_body(candidate, key="repeat-confirm"), first_status=201)
    replay(path + "/lifecycle", {"action": "start", "idempotency_key": "repeat-start"}, first_status=200)
    replay(path + "/progress-events", event_body(candidate.day["activities"][0]["activity_id"], key="repeat-progress"), first_status=201)
    result, _ = send(client, {"interest_changes": [interest("change_priority", "place:park", "设为想去", priority="want")]},
                     text="设为想去", trip=candidate.trip_id, event="repeat-message")
    for conversation in (None, result["conversation_id"]):
        repeated, model = send(client, {}, trip=candidate.trip_id, event="repeat-message", conversation=conversation)
        assert repeated == result and not model.calls
    proposal = result["proposals"][0]
    accepted = accept(client, proposal, key="repeat-proposal")
    assert accept(client, proposal, key="repeat-proposal") == accepted
    assert accept(client, proposal, key="repeat-proposal") == accepted
    replay(path + "/lifecycle", {"action": "finish", "idempotency_key": "repeat-finish"}, first_status=200)
    for model, expected in ((PlanningJob, 3), (ItineraryVersion, 1), (ConfirmationReceipt, 1),
                            (ProgressEvent, 1), (AgentTurn, 1), (ChangeProposal, 1), (InterestSnapshot, 2), (RequirementRevision, 1)):
        assert db_session.scalar(select(func.count()).select_from(model)) == expected
    assert str(db_session.get(Trip, candidate.trip_id).current_itinerary_version_id) == receipt["itinerary_version"]["itinerary_version_id"]
    assert db_session.get(Trip, candidate.trip_id).lifecycle_start_key == "repeat-start"
    assert db_session.get(Trip, candidate.trip_id).lifecycle_finish_key == "repeat-finish"


def test_model_unavailable_preserves_workspace_and_formal_and_returns_retry(client, s6_candidate, db_session):
    candidate = s6_candidate
    formal = confirm(client, candidate)
    trip = db_session.get(Trip, candidate.trip_id)
    before = deepcopy((trip.basket_revision, trip.requirement_revision, trip.current_interest_snapshot_id,
                       trip.expense_revision, trip.progress_version, trip.current_itinerary_version_id,
                       current_document(db_session, trip)))
    result, model = send(client, trip=candidate.trip_id, text="改为公交并重新规划", event="failed-model",
                         script=[ModelError("offline"), ModelError("offline")])
    assert result["stop_reason"] == "model_error" and len(model.calls) == 1
    assert not result["applied"] and not result["proposals"]
    assert "重试" in result["display_text"] and "小汴梁暂时不可用" in result["display_text"]
    db_session.expire_all()
    trip = db_session.get(Trip, candidate.trip_id)
    assert (trip.basket_revision, trip.requirement_revision, trip.current_interest_snapshot_id,
            trip.expense_revision, trip.progress_version, trip.current_itinerary_version_id,
            current_document(db_session, trip)) == before
    for table, expected in ((ItineraryVersion, 1), (ConfirmationReceipt, 1), (PlanningJob, 1), (RequirementRevision, 1)):
        assert db_session.scalar(select(func.count()).select_from(table)) == expected
    assert result["itinerary_version_id"] == formal["itinerary_version"]["itinerary_version_id"]
