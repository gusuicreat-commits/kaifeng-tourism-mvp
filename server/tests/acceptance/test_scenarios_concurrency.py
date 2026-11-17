from threading import Barrier
from uuid import UUID

from sqlalchemy import func, select, update

from bianliang.itinerary import confirmation
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.jobs.models import PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.requirements.models import RequirementRevision
from bianliang.requirements.service import current_document
from bianliang.workflow.models import ChangeProposal
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from tests.acceptance.conftest import api_client
from tests.itinerary_helpers import confirm_body, event_body, generate
from tests.s3_helpers import change
from tests.test_replan_s10 import conflict, proposal_body
from tests.test_workspace import OWNER
from tests.test_workspace_concurrency import concurrent_requests


def formal(sessions):
    candidate = generate(sessions)
    with api_client(sessions) as client:
        response = client.post(f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm", headers=OWNER,
                               json=confirm_body(candidate))
        assert response.status_code == 201, response.text
        version = UUID(response.json()["itinerary_version"]["itinerary_version_id"])
    return candidate, version


def unchanged_formal(session, candidate, version):
    assert session.get(Trip, candidate.trip_id).current_itinerary_version_id == version
    assert session.scalar(select(func.count()).select_from(ItineraryVersion)) == 1
    assert session.scalar(select(func.count()).select_from(ConfirmationReceipt)) == 1


def winner_and_conflict(responses, detail):
    assert sorted(response.status_code for response in responses) in ([200, 409], [201, 409])
    winner = next(i for i, response in enumerate(responses) if response.is_success)
    assert responses[1 - winner].json()["detail"] == detail
    return winner


def test_simultaneous_patch_conditions_commits_one_whole_revision(planning_database):
    sessions = planning_database
    candidate, version = formal(sessions)
    requests = [("PATCH", f"/api/v2/trips/{candidate.trip_id}/requirements", {
        "expected_revision": 1, "changes": [change("party", {"size": size, "breakdown": None}), change("transport_modes", [mode])]})
        for size, mode in ((3, "walk"), (4, "transit"))]
    responses = concurrent_requests(sessions, requests)
    winner = winner_and_conflict(responses, "revision_conflict")
    assert responses[1 - winner].json()["current_revision"] == 2
    with sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        assert trip.requirement_revision == 2
        assert session.scalar(select(func.count()).select_from(RequirementRevision)) == 2
        doc = current_document(session, trip)
        for row in requests[winner][2]["changes"]:
            assert doc[row["field"]]["value"] == row["value"]
        unchanged_formal(session, candidate, version)


def test_simultaneous_basket_edits_commit_one_complete_item(planning_database):
    sessions = planning_database
    candidate, version = formal(sessions)
    with sessions() as session:
        original = session.get(InterestSnapshot, session.get(Trip, candidate.trip_id).current_interest_snapshot_id)
    requests = [("PUT", f"/api/v2/trips/{candidate.trip_id}/basket/items/place:park", {
        "expected_revision": 4, "priority": priority, "rank": rank, "note": note})
        for priority, rank, note in (("want", 1, "first edit"), ("backup", 2, "second edit"))]
    responses = concurrent_requests(sessions, requests)
    winner = winner_and_conflict(responses, "revision_conflict")
    assert responses[1 - winner].json()["current_revision"] == 5
    with sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        row = session.scalar(select(BasketItem).where(BasketItem.trip_id == trip.trip_id, BasketItem.item_id == "place:park"))
        assert trip.basket_revision == row.updated_revision == 5
        assert (row.priority, row.rank, row.note) == tuple(requests[winner][2][field] for field in ("priority", "rank", "note"))
        assert session.scalar(select(func.count()).select_from(BasketItem)) == 4
        assert session.get(InterestSnapshot, original.snapshot_id).entries == original.entries
        assert trip.current_interest_snapshot_id == original.snapshot_id
        unchanged_formal(session, candidate, version)


def test_simultaneous_progress_events_commit_one_event_and_version(planning_database):
    sessions = planning_database
    candidate, version = formal(sessions)
    path = f"/api/v2/trips/{candidate.trip_id}"
    with api_client(sessions) as client:
        assert client.post(path + "/lifecycle", headers=OWNER,
                           json={"action": "start", "idempotency_key": "start"}).status_code == 200
    requests = [("POST", path + "/progress-events", event_body(candidate.day["activities"][0]["activity_id"],
                 kind, key=kind)) for kind in ("completed", "skipped")]
    responses = concurrent_requests(sessions, requests)
    winner = winner_and_conflict(responses, "progress_version_conflict")
    assert responses[1 - winner].json()["kind"] == "version_conflict"
    with sessions() as session:
        assert session.get(Trip, candidate.trip_id).progress_version == 1
        rows = list(session.scalars(select(ProgressEvent)))
        assert len(rows) == 1 and rows[0].kind == requests[winner][2]["kind"]
        unchanged_formal(session, candidate, version)


def test_simultaneous_accepts_of_one_adjustment_commit_one_revision_and_job(planning_database):
    sessions = planning_database
    job, _, proposals = conflict(sessions)
    selected = next(row for row in proposals if row.payload["adjustment"] == "extend_window")
    with sessions() as session:
        jobs_before = session.scalar(select(func.count()).select_from(PlanningJob))
    requests = [("POST", f"/api/v2/trips/{job.trip_id}/proposals/{selected.proposal_id}/confirm",
                 proposal_body(selected, idempotency_key=key)) for key in ("first", "second")]
    responses = concurrent_requests(sessions, requests)
    winner = winner_and_conflict(responses, "proposal_stale")
    with sessions() as session:
        trip = session.get(Trip, job.trip_id)
        assert trip.requirement_revision == 2
        assert trip.current_itinerary_version_id is None
        assert session.scalar(select(func.count()).select_from(RequirementRevision)) == 2
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == jobs_before + 1
        assert session.scalar(select(func.count()).select_from(ChangeProposal).where(ChangeProposal.status == "accepted")) == 1
        saved = session.get(ChangeProposal, selected.proposal_id)
        assert saved.receipt["response"] == responses[winner].json()
        assert saved.idempotency_key == requests[winner][2]["idempotency_key"]


def test_simultaneous_confirmation_of_two_candidates_commits_one_version(planning_database, monkeypatch):
    sessions = planning_database
    first = generate(sessions)
    second = generate(sessions, trip_id=first.trip_id)
    # Both tabs can pass precheck before either confirmation acquires the trip lock.
    with sessions.begin() as session:
        session.execute(update(CandidatePlan).where(CandidatePlan.candidate_id == first.candidate_id).values(status="confirmable"))
    barrier, original = Barrier(2), confirmation.precheck

    def simultaneous(*args):
        checked = original(*args)
        barrier.wait(timeout=10)
        return checked

    monkeypatch.setattr(confirmation, "precheck", simultaneous)
    requests = [("POST", f"/api/v2/trips/{first.trip_id}/itinerary/confirm", confirm_body(row)) for row in (first, second)]
    responses = concurrent_requests(sessions, requests)
    winner = winner_and_conflict(responses, "base_version_conflict")
    assert responses[1 - winner].json()["kind"] == "version_conflict"
    with sessions() as session:
        versions = list(session.scalars(select(ItineraryVersion)))
        receipts = list(session.scalars(select(ConfirmationReceipt)))
        assert len(versions) == len(receipts) == 1
        assert str(versions[0].source_candidate_id) == requests[winner][2]["candidate_id"]
        assert session.get(Trip, first.trip_id).current_itinerary_version_id == versions[0].itinerary_version_id
        assert sorted(session.scalars(select(CandidatePlan.status))) == ["confirmed", "superseded"]
