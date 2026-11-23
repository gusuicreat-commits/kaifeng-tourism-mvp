from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from bianliang.content import models as content
from bianliang.itinerary import confirmation
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.itinerary.schemas import ConfirmItinerary
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from tests.itinerary_helpers import (
    BASE, OWNER_REF, active_candidate, confirm, confirm_body, confirmed_candidate, generate, lifecycle, post_event, s6_candidate,
)
from tests.planning_helpers import DAY, enqueue, worker
from tests.s3_helpers import change
from tests.test_replan_s10 import replan, saved_candidate
from tests.test_workspace import OWNER


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_confirmation_copies_candidate_and_is_idempotent(client, s6_candidate, planning_sessions, db_session):
    candidate = s6_candidate
    with planning_sessions.begin() as session:
        enqueue(session, [], trip_id=candidate.trip_id)
    # A new preview supersedes the old one; restore it only to exercise confirmation's sibling handling.
    assert worker(planning_sessions).run_once()
    with planning_sessions.begin() as session:
        session.execute(update(CandidatePlan).where(CandidatePlan.candidate_id == candidate.candidate_id).values(status="confirmable"))
        siblings = list(session.scalars(select(CandidatePlan).where(CandidatePlan.candidate_id != candidate.candidate_id)))
        siblings[0].status = "draft"
    body = confirm_body(candidate, key="click")
    path = f"{BASE}/{candidate.trip_id}/itinerary/confirm"
    response = client.post(path, headers=OWNER, json=body)
    assert response.status_code == 201, response.text
    result = response.json()
    version = result["itinerary_version"]
    assert version["version_no"] == 1 and version["previous_version_id"] is None
    assert version["source_candidate_id"] == str(candidate.candidate_id)
    assert version["content"] == {field: getattr(candidate, field) for field in confirmation.CONTENT_FIELDS}
    assert version["engine_version"] == candidate.engine_version and version["policy_version"] == candidate.policy_version
    assert version["contract_version"] == candidate.contract_version
    assert {ref["type"] for ref in version["fact_refs"]} >= {"place", "opening_rule", "session", "vendor"}
    trip = client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()
    assert trip["current_itinerary_version_id"] == version["itinerary_version_id"]
    assert trip["lifecycle"] == "confirmed" and trip["progress_version"] == 0
    with planning_sessions() as session:
        assert session.get(CandidatePlan, candidate.candidate_id).status == "confirmed"
        assert all(row == "superseded" for row in session.scalars(select(CandidatePlan.status).where(
            CandidatePlan.trip_id == candidate.trip_id, CandidatePlan.candidate_id != candidate.candidate_id)))
    assert client.post(path, headers=OWNER, json=body).status_code == 200
    assert client.post(path, headers=OWNER, json=body).json() == result
    assert count(db_session, ItineraryVersion) == count(db_session, ConfirmationReceipt) == 1
    assert count(db_session, ProgressEvent) == 0
    for field, value in (("candidate_id", str(uuid4())), ("expected_progress_version", 1),
                         ("expected_base_itinerary_version_id", str(uuid4()))):
        conflict = client.post(path, headers=OWNER, json={**body, field: value})
        assert conflict.status_code == 409 and conflict.json()["detail"] == "idempotency_key_reused"


@pytest.mark.parametrize("status,code", [("draft", "candidate_not_confirmable"), ("invalidated", "candidate_not_current"),
                                       ("superseded", "candidate_not_current"), ("confirmed", "candidate_not_current")])
def test_confirmation_status_precheck(client, s6_candidate, db_session, status, code):
    db_session.execute(update(CandidatePlan).where(CandidatePlan.candidate_id == s6_candidate.candidate_id).values(status=status))
    db_session.commit()
    result = confirm(client, s6_candidate, status=422 if status == "draft" else 409)
    assert result["detail"] == code
    if status == "draft":
        assert result["issues"] == s6_candidate.review["issues"]
    assert count(db_session, ItineraryVersion) == 0


def test_independent_review_runs_before_lock_and_rejects_bad_schedule(client, s6_candidate, db_session, monkeypatch):
    original = confirmation.review
    called = []

    locks = db_session.scalar(text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'RowShareLock'"))

    def independent(snapshot, schedule):
        assert db_session.scalar(text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'RowShareLock'")) == locks
        schedule[0]["end"] = schedule[0]["start"]
        checked = original(snapshot, schedule)
        called.append(checked)
        return checked

    monkeypatch.setattr(confirmation, "review", independent)
    result = confirm(client, s6_candidate, status=422)
    assert result["detail"] == "review_failed" and result["issues"] == called[0]["issues"]
    assert count(db_session, ItineraryVersion) == 0


@pytest.mark.parametrize("kind,model", [("session", content.ShowSession), ("opening_rule", content.OpeningRule),
                                      ("vendor", content.Vendor), ("place", content.Place)])
def test_changed_critical_facts_require_new_preview(client, s6_candidate, db_session, kind, model):
    snapshot = db_session.get(PlanningInputSnapshot, s6_candidate.input_snapshot_id)
    identity, frozen = next(iter(snapshot.fact_snapshot["facts"][kind].items()))
    primary = model.__mapper__.primary_key[0]
    db_session.execute(update(model).where(primary == identity).values(revision=frozen["revision"] + 1))
    db_session.commit()
    result = confirm(client, s6_candidate, status=409)
    assert result["detail"] == "facts_changed"
    assert result["changes"] == [{"type": kind, "id": identity, "expected_revision": frozen["revision"],
                                   "current_revision": frozen["revision"] + 1}]
    assert count(db_session, ItineraryVersion) == 0


@pytest.mark.parametrize("mutation", ["requirements", "expenses", "interests"])
def test_changed_inputs_cannot_confirm(client, s6_candidate, mutation):
    path = f"{BASE}/{s6_candidate.trip_id}"
    if mutation == "requirements":
        response = client.patch(path + "/requirements", headers=OWNER,
                                json={"expected_revision": 1, "changes": [change("pace", "relaxed")]})
    elif mutation == "expenses":
        response = client.post(path + "/expenses", headers=OWNER, json={
            "expected_expense_revision": 0, "kind": "payment", "amount_minor": 1000, "currency": "CNY",
            "category": "food", "payment_scope": "full", "provenance": {"channel": "text"},
        })
    else:
        response = client.put(path + "/basket/items/place:park", headers=OWNER,
                              json={"expected_revision": 4, "priority": "want"})
        assert response.status_code == 200
        response = client.post(path + "/interests/confirm", headers=OWNER, json={"expected_revision": 5})
    assert response.is_success, response.text
    result = confirm(client, s6_candidate, status=409)
    assert result == {"detail": "inputs_changed", "kind": "version_conflict"}
    assert client.get(f"/api/v2/candidates/{s6_candidate.candidate_id}", headers=OWNER).json()["is_current_input"] is False


def test_second_confirmation_keeps_immutable_history_and_in_progress_lifecycle(client, active_candidate, planning_sessions,
                                                                              db_session, monkeypatch):
    candidate = active_candidate
    first = db_session.scalar(select(ItineraryVersion))
    before = deepcopy(first.content)
    first_id = first.itinerary_version_id
    event = post_event(client, candidate, kind="started")
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)
    job = replan(planning_sessions, candidate.trip_id, anchor="09:10")
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    other = saved_candidate(planning_sessions, job)
    second = confirm(client, other, base=first_id, progress=1)["itinerary_version"]
    assert second["version_no"] == 2 and second["previous_version_id"] == str(first_id)
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["lifecycle"] == "in_progress"
    history = client.get(f"{BASE}/{candidate.trip_id}/itinerary/versions/1", headers=OWNER).json()
    assert history["itinerary_version_id"] == str(first_id) and len(history["versions"]) == 2
    assert history["day"][0]["progress"]["last_event_id"] == event["event_id"]
    db_session.expire_all()
    assert db_session.get(ItineraryVersion, first_id).content == before
    assert history["day"][0]["progress"]["state"] == "in_progress"
    latest = client.get(f"{BASE}/{candidate.trip_id}/itinerary", headers=OWNER).json()
    assert latest["version_no"] == 2 and latest["day"][0]["progress"]["state"] == "in_progress"


def test_progress_changes_reject_old_candidate_and_client_versions_are_checked(client, confirmed_candidate, planning_sessions):
    candidate = generate(planning_sessions, trip_id=confirmed_candidate.trip_id)
    lifecycle(client, candidate.trip_id, "start")
    base = client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["current_itinerary_version_id"]
    assert confirm(client, candidate, base=uuid4(), status=409)["detail"] == "base_version_conflict"
    assert confirm(client, candidate, base=base, progress=1, status=409) == {"detail": "progress_changed", "kind": "version_conflict"}
    post_event(client, confirmed_candidate)
    assert confirm(client, candidate, base=base, progress=1, status=409) == {"detail": "progress_changed", "kind": "version_conflict"}
    assert client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER).json()["is_current_input"] is False


@pytest.mark.parametrize("table,field", [("itinerary_versions", "version_no"), ("confirmation_receipts", "idempotency_key")])
@pytest.mark.parametrize("operation", ["update", "delete"])
def test_formal_records_cannot_be_mutated(db_session, confirmed_candidate, table, field, operation):
    statement = f"DELETE FROM {table}" if operation == "delete" else f"UPDATE {table} SET {field}={field}"
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(text(statement))


def test_owner_and_trip_checks_do_not_expose_candidates(client, s6_candidate):
    body = confirm_body(s6_candidate)
    path = f"{BASE}/{s6_candidate.trip_id}/itinerary/confirm"
    assert client.post(path, json=body).status_code == 401
    response = client.post(path, headers={"X-BL-Owner": "other"}, json=body)
    assert response.status_code == 404 and response.json()["detail"] == "candidate_not_found"
    other = client.post(BASE, headers=OWNER, json={}).json()
    response = client.post(f"{BASE}/{other['trip_id']}/itinerary/confirm", headers=OWNER, json=body)
    assert response.status_code == 404 and response.json()["detail"] == "candidate_not_found"


@pytest.mark.parametrize("scenario", ["different_candidates", "same_request", "reused_key"])
def test_concurrent_confirmations_serialize_by_trip(planning_database, monkeypatch, scenario):
    sessions = planning_database
    first = generate(sessions)
    second = first if scenario == "same_request" else generate(sessions, trip_id=first.trip_id)
    with sessions.begin() as session:
        session.execute(update(CandidatePlan).where(CandidatePlan.candidate_id == first.candidate_id).values(status="confirmable"))
    barrier = Barrier(2)
    original = confirmation.precheck

    def together(*args):
        prepared = original(*args)
        barrier.wait(timeout=10)
        return prepared

    monkeypatch.setattr(confirmation, "precheck", together)

    def submit(candidate):
        with sessions() as session:
            try:
                result, created = confirmation.confirm(session, first.trip_id, OWNER_REF,
                    ConfirmItinerary(**confirm_body(candidate, key=uuid4().hex if scenario == "different_candidates" else "same")))
                return (201 if created else 200), result.model_dump(mode="json")
            except ItineraryError as error:
                session.rollback()
                return error.status_code, error.body

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(submit, [first, second]))
    if scenario == "same_request":
        assert sorted(code for code, _ in results) == [200, 201]
        assert results[0][1] == results[1][1]
    elif scenario == "different_candidates":
        assert sorted(code for code, _ in results) == [201, 409]
        assert next(body for code, body in results if code == 409) == {"detail": "base_version_conflict", "kind": "version_conflict"}
    else:
        assert sorted(code for code, _ in results) == [201, 409]
        assert next(body for code, body in results if code == 409) == {"detail": "idempotency_key_reused"}
    with sessions() as session:
        assert count(session, ItineraryVersion) == count(session, ConfirmationReceipt) == 1


def test_draft_rejection_includes_real_review_issues(client, planning_sessions, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])

    def incomplete(problem):
        from bianliang.planner.solver import solve

        return solve(problem).model_copy(update={"schedule": []})

    assert worker(planning_sessions, engine=incomplete).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
    db_session.commit()
    assert candidate.status == "draft" and candidate.review["issues"]
    assert confirm(client, candidate, status=422) == {"detail": "candidate_not_confirmable", "issues": candidate.review["issues"]}
