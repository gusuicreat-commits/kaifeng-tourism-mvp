from uuid import uuid4

import pytest
from sqlalchemy import select

from bianliang.planning.models import CandidatePlan
from tests.itinerary_helpers import confirm, lifecycle, event_body
from tests.planning_helpers import DAY, document, enqueue, worker
from tests.s3_helpers import BUDGET, change
from tests.test_workspace import BASE, OWNER


def test_current_itinerary_exposes_candidate_and_budget_survives_confirmation_and_progress(
        client, db_session, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(budget={
            "state": "value", "strength": "soft", "value": BUDGET}))
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
    assert candidate.status == "confirmable"
    db_session.commit()
    budget_url = f"{BASE}/{job.trip_id}/budget-summary?candidate_id={candidate.candidate_id}"
    before = client.get(budget_url, headers=OWNER).json()
    confirm(client, candidate)
    itinerary = client.get(f"{BASE}/{job.trip_id}/itinerary", headers=OWNER).json()
    assert itinerary["source_candidate_id"] == str(candidate.candidate_id)
    after = client.get(budget_url, headers=OWNER)
    assert after.status_code == 200, after.text
    assert after.json()["estimated_pending"] == before["estimated_pending"]
    lifecycle(client, job.trip_id, "start")
    activity = candidate.day["activities"][0]
    response = client.post(f"{BASE}/{job.trip_id}/progress-events", headers=OWNER,
                           json=event_body(activity["activity_id"], kind="skipped"))
    assert response.status_code == 201, response.text
    assert client.get(budget_url, headers=OWNER).json()["estimated_pending"] == before["estimated_pending"]
    assert client.get(budget_url, headers={"X-BL-Owner": "other"}).status_code == 404
    with planning_sessions.begin() as session:
        next_job = enqueue(session, [], trip_id=job.trip_id)
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        next_candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == next_job.job_id))
    db_session.commit()
    confirm(client, next_candidate, base=itinerary["itinerary_version_id"], progress=1)
    assert client.get(budget_url, headers=OWNER).status_code == 409
    budget_url = f"{BASE}/{job.trip_id}/budget-summary?candidate_id={next_candidate.candidate_id}"
    assert client.get(budget_url, headers=OWNER).status_code == 200
    response = client.post(f"{BASE}/{job.trip_id}/expenses", headers=OWNER, json={
        "expected_expense_revision": 0, "kind": "payment", "amount_minor": 1000,
        "currency": "CNY", "category": "tickets", "covered_item_id": "place:park",
        "covered_dates": [str(DAY)], "payment_scope": "full", "provenance": {"channel": "card"}})
    assert response.status_code == 201, response.text
    stale = client.get(budget_url, headers=OWNER)
    assert stale.status_code == 409 and stale.json()["detail"] == "candidate_not_current"


@pytest.mark.parametrize("mutation", ["party", "commitment", "interests"])
def test_confirmed_candidate_budget_rejects_changed_conditions(client, db_session, planning_sessions, mutation):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
    db_session.commit()
    confirm(client, candidate)
    if mutation == "party":
        response = client.patch(f"{BASE}/{job.trip_id}/requirements", headers=OWNER, json={
            "expected_revision": 1, "changes": [change("party", {"size": 3})]})
        assert response.status_code == 200, response.text
    elif mutation == "commitment":
        response = client.put(f"{BASE}/{job.trip_id}/commitments/{uuid4()}", headers=OWNER, json={
            "expected_lodging_revision": 0, "kind": "booked_activity", "item_id": "place:park",
            "date": str(DAY), "provenance": {"channel": "card"}})
        assert response.status_code == 200, response.text
    else:
        trip = client.get(f"{BASE}/{job.trip_id}", headers=OWNER).json()
        response = client.put(f"{BASE}/{job.trip_id}/basket/items/place:park", headers=OWNER, json={
            "expected_revision": trip["basket_revision"], "priority": "want"})
        assert response.status_code == 200, response.text
        response = client.post(f"{BASE}/{job.trip_id}/interests/confirm", headers=OWNER,
                               json={"expected_revision": response.json()["basket_revision"]})
        assert response.status_code == 200, response.text
    response = client.get(f"{BASE}/{job.trip_id}/budget-summary", headers=OWNER,
                          params={"candidate_id": str(candidate.candidate_id)})
    assert response.status_code == 409 and response.json()["detail"] == "candidate_not_current"
