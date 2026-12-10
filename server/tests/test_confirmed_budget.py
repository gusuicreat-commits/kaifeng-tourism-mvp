from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs.models import PlanningJob
from bianliang.planning.models import CandidatePlan
from tests.itinerary_helpers import confirm, lifecycle, event_body
from tests.planning_helpers import DAY, document, enqueue, worker
from tests.s3_helpers import BUDGET, change, expense
from tests.test_multiday_costs import ticket
from tests.test_replan_s10 import replan, saved_candidate
from tests.test_workspace import BASE, OWNER


def test_current_itinerary_exposes_candidate_and_budget_survives_confirmation_and_progress(
        client, db_session, planning_sessions, monkeypatch):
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
    assert before["estimated_pending"]["known_count"] == 2
    assert before["estimated_pending"]["known_total_minor"] == 0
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
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)
    next_job = replan(planning_sessions, job.trip_id, anchor="09:10", location={"place_id": "start"})
    assert worker(planning_sessions).run_once(job_id=next_job.job_id)
    next_candidate = saved_candidate(planning_sessions, next_job)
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
    updated = client.get(budget_url, headers=OWNER)
    assert updated.status_code == 200, updated.text
    assert updated.json()["paid_included_minor"] == 1000


def test_recording_payment_updates_only_the_current_cost_view(client, db_session, planning_sessions, planning_catalog):
    ticket(planning_catalog, "paid-park", [("place", "park")], 10000)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(budget={
            "state": "value", "strength": "soft", "value": BUDGET}))
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    db_session.commit()
    key = uuid4().hex
    confirmed = confirm(client, candidate, key=key)
    trip = {"trip_id": job.trip_id}
    itinerary_url = f"{BASE}/{job.trip_id}/itinerary"
    original = client.get(itinerary_url, headers=OWNER).json()
    estimate = next(item for item in original["costs"]["items"] if item.get("item_id") == "place:park")
    assert estimate["amount_minor"] == 20000

    recorded = expense(client, trip, revision=0, covered_item_id="place:park", amount_minor=20000)
    updated = client.get(itinerary_url, headers=OWNER).json()
    assert updated["days"] == original["days"] and updated["version_no"] == original["version_no"]
    paid = next(item for item in updated["costs"]["items"] if item.get("item_id") == "place:park")
    assert paid["amount_minor"] == 0 and paid["covered_by_expense_id"] == recorded["expense"]["expense_id"]
    assert paid["estimated_before_payment_minor"] == 20000
    day = datetime.fromisoformat(recorded["expense"]["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date()
    note = f"预计待付费用已扣除你在 {day.month} 月 {day.day} 日记录的付款"
    assert updated["costs"]["expense_offset_note"] == note
    summary = updated["budget_summary"]
    assert summary["expense_revision"] == 1 and summary["paid_included_minor"] == 20000
    assert summary["estimated_pending"]["known_total_minor"] == original["budget_summary"]["estimated_pending"]["known_total_minor"] - 20000
    assert summary["estimated_pending"]["known_count"] == original["budget_summary"]["estimated_pending"]["known_count"] == 3
    assert note in summary["notes"]
    assert confirm(client, candidate, key=key, status=200) == confirmed

    expense(client, trip, revision=1, kind="refund", amount_minor=20000, refund_of_expense_id=recorded["expense"]["expense_id"])
    refunded = client.get(itinerary_url, headers=OWNER).json()
    assert refunded["costs"] == original["costs"]
    assert refunded["budget_summary"]["paid_included_minor"] == 0
    with planning_sessions() as session:
        assert session.scalars(select(PlanningJob.job_id).where(PlanningJob.trip_id == job.trip_id)).all() == [job.job_id]
        version = session.scalar(select(ItineraryVersion).where(ItineraryVersion.trip_id == job.trip_id))
        assert version.content == confirmed["itinerary_version"]["content"]


def test_expense_only_change_keeps_adjustment_preview_available(client, db_session, planning_sessions, monkeypatch):
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    db_session.commit()
    base = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    adjustment = replan(planning_sessions, job.trip_id, anchor="09:00", location={"place_id": "start"})
    assert worker(planning_sessions).run_once(job_id=adjustment.job_id)
    proposal = saved_candidate(planning_sessions, adjustment)
    assert proposal is not None and proposal.status == "confirmable"
    db_session.commit()
    trip_url = f"{BASE}/{job.trip_id}"
    preview_url = f"/api/v2/candidates/{proposal.candidate_id}"
    before = client.get(preview_url, headers=OWNER).json()
    assert before["is_current_input"]

    expense(client, {"trip_id": job.trip_id}, revision=0, covered_item_id="place:park")
    trip = client.get(trip_url, headers=OWNER).json()
    assert trip["latest_adjustment"]["job_id"] == str(adjustment.job_id)
    assert client.get(f"/api/v2/planning-jobs/{adjustment.job_id}", headers=OWNER).json()["can_preview_adjustment"]
    preview = client.get(preview_url, headers=OWNER).json()
    assert preview["days"] == before["days"]
    assert not preview["confirmable"] and not preview["is_current_input"]
    assert preview["budget_summary"]["paid_included_minor"] == 10000
    assert any(row.get("covered_by_expense_id") for row in preview["costs"]["items"])
    confirm(client, proposal, base=base, status=409)


def test_draft_preview_keeps_frozen_costs_after_payment(client, db_session, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    db_session.commit()
    preview_url = f"/api/v2/candidates/{candidate.candidate_id}"
    original = client.get(preview_url, headers=OWNER).json()
    expense(client, {"trip_id": job.trip_id}, revision=0, covered_item_id="place:park")
    stale = client.get(preview_url, headers=OWNER).json()
    assert stale["costs"] == original["costs"] and "budget_summary" not in stale
    assert not stale["is_current_input"] and not stale["confirmable"]
    assert client.get(f"{BASE}/{job.trip_id}/budget-summary", headers=OWNER,
                      params={"candidate_id": candidate.candidate_id}).status_code == 409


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


def test_draft_only_save_is_refused_once_the_itinerary_is_confirmed(client, db_session, planning_sessions):
    # 条件页自动保存带 draft_only：别处已确认行程后不能悄悄改条件、触发重排，要游客自己点保存。
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
    db_session.commit()
    url = f"{BASE}/{job.trip_id}/requirements"
    body = {"expected_revision": 1, "changes": [change("party", {"size": 3})], "draft_only": True}
    confirm(client, candidate)
    refused = client.patch(url, headers=OWNER, json=body)
    assert refused.status_code == 409 and refused.json()["detail"] == "itinerary_already_confirmed"
    assert client.get(url, headers=OWNER).json()["revision"] == 1
    assert client.patch(url, headers=OWNER, json={**body, "draft_only": False}).status_code == 200
