from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.itinerary.confirmation import confirm
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.solver import solve
from bianliang.planning.review import review
from bianliang.workspace.coverage_models import CoverageException
from bianliang.workspace.models import InterestSnapshot, Trip
from bianliang.workspace import service as workspace
from bianliang.workspace.schemas import BasketItemWrite
from tests.assistant_helpers import accept, send
from tests.itinerary_helpers import frozen_body
from tests.planning_helpers import document, enqueue, worker
from tests.test_replan_s10 import saved_candidate, job_result
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]


@pytest.fixture(autouse=True)
def committed_catalog(db_session, planning_catalog):
    db_session.commit()


def food_only_result(sessions, *, must=False):
    doc = document(day_windows={"default": {"start": "09:00", "end": "10:00"}, "overrides": {}})
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must" if must else "want"), ("vendor:vendor1", "must")], doc)

    def engine(problem):
        problem = problem.model_copy(deep=True, update={"is_replan": True})
        if must:
            # Exercise independent review of a substituted engine that omits a must.
            problem.interests[0].priority = "want"
        return solve(problem)
    worker(sessions, engine=engine).run_once(job_id=job.job_id)
    candidate = saved_candidate(sessions, job)
    assert candidate and candidate.status == "draft", job_result(sessions, job)
    assert not candidate.coverage["play"]["covered_items"]
    with sessions() as session:
        snapshot_id = session.get(Trip, job.trip_id).current_interest_snapshot_id
    return job, candidate, snapshot_id


def body(job, snapshot_id, **override):
    return {"group": "play", "interest_snapshot_id": str(snapshot_id), "source_job_id": str(job.job_id),
            "idempotency_key": uuid4().hex, "provenance": {"channel": "card"}, **override}


def accept_exception(client, job, snapshot_id, *, status=200, **override):
    response = client.post(f"/api/v2/trips/{job.trip_id}/coverage-exceptions", headers=OWNER,
                           json=body(job, snapshot_id, **override))
    assert response.status_code == status, response.text
    return response.json()


def test_food_only_draft_accepts_exception_then_new_candidate_is_confirmable(client, planning_sessions):
    job, candidate, snapshot_id = food_only_result(planning_sessions)
    view = client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER).json()
    assert view["coverage_exception_offer"] == {"group": "play", "allowed": True, "blocking_must_items": []}
    result = client.get(f"/api/v2/planning-jobs/{job.job_id}", headers=OWNER).json()
    assert result["result_ref"]["coverage_exception_offer"]["allowed"]
    with planning_sessions() as session:
        count = session.scalar(select(func.count()).select_from(PlanningJob))
        original = deepcopy(session.get(InterestSnapshot, snapshot_id).entries)
    first = accept_exception(client, job, snapshot_id, idempotency_key="accept-once")
    assert first["status"] == "active" and first["source_job_id"] == str(job.job_id)
    assert accept_exception(client, job, snapshot_id, idempotency_key="accept-once") == first
    with planning_sessions.begin() as session:
        trip = session.get(Trip, job.trip_id)
        assert trip.coverage_revision == 1
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == count
        assert session.get(InterestSnapshot, snapshot_id).entries == original
        assert not jobs.is_current_input(session.get(PlanningInputSnapshot, job.input_snapshot_id), trip)
        fresh, _ = jobs.create_job(session, job.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="regenerate"))
        assert session.get(PlanningInputSnapshot, fresh.input_snapshot_id).context["coverage_exceptions"][0]["exception_id"] == first["exception_id"]
    worker(planning_sessions).run_once(job_id=fresh.job_id)
    saved = saved_candidate(planning_sessions, fresh)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, fresh)
    assert saved.coverage["play"]["exception_accepted"] and saved.coverage["play"]["covered_items"] == []
    with planning_sessions() as session:
        receipt, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert receipt.itinerary_version.version_no == 1


def test_effective_play_must_blocks_exception_and_lists_items(client, planning_sessions, db_session):
    job, candidate, snapshot_id = food_only_result(planning_sessions, must=True)
    offer = client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER).json()["coverage_exception_offer"]
    db_session.commit()
    assert offer["allowed"] is False and offer["blocking_must_items"] == [{"item_id": "place:park", "title": "park"}]
    result = accept_exception(client, job, snapshot_id, status=422)
    assert result["detail"] == "must_items_remain" and result["blocking_must_items"] == offer["blocking_must_items"]
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(CoverageException)) == 0
        assert session.get(InterestSnapshot, snapshot_id).entries[0]["priority"] == "must"


def test_changed_interest_snapshot_stops_applying_old_exception(client, planning_sessions):
    job, _, snapshot_id = food_only_result(planning_sessions)
    accept_exception(client, job, snapshot_id)
    with planning_sessions.begin() as session:
        trip = session.get(Trip, job.trip_id)
        workspace.put_item(session, trip.trip_id, OWNER_REF, "place:otherpark", BasketItemWrite(
            expected_revision=trip.basket_revision, priority="want"))
        workspace.confirm_interests(session, trip.trip_id, OWNER_REF, trip.basket_revision)
        fresh, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, schemas.CreateJob(kind="initial", idempotency_key="new-interests"))
        assert session.get(PlanningInputSnapshot, fresh.input_snapshot_id).context["coverage_exceptions"] == []
    worker(planning_sessions).run_once(job_id=fresh.job_id)
    saved = saved_candidate(planning_sessions, fresh)
    result = job_result(planning_sessions, fresh)
    assert saved is None and result["business_result"] == "proven_conflict"
    assert any(row["group"] == "play" for row in result["result_ref"]["coverage_exception_offers"])
    assert accept_exception(client, job, snapshot_id, status=409)["detail"] == "interest_snapshot_changed"


def test_assistant_only_proposes_coverage_exception_until_button_acceptance(client, planning_sessions):
    job, _, snapshot_id = food_only_result(planning_sessions)
    response, _ = send(client, {"intents": [{"kind": "feedback"}], "coverage_exception": {
        "group": "play", "source_job_id": str(job.job_id), "quote": "那就只安排吃的吧"}},
        text="那就只安排吃的吧", trip=job.trip_id)
    assert len(response["proposals"]) == 1 and response["proposals"][0]["kind"] == "coverage_exception"
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(CoverageException)) == 0
        before = session.scalar(select(func.count()).select_from(PlanningJob))
    followup, _ = send(client, {"intents": [{"kind": "feedback"}]}, text="可以", trip=job.trip_id,
                       conversation=response["conversation_id"])
    assert not followup["applied"]
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(CoverageException)) == 0
    receipt = accept(client, response["proposals"][0], key="accept-proposal")
    assert receipt["coverage_exception"]["interest_snapshot_id"] == str(snapshot_id)
    assert accept(client, response["proposals"][0], key="accept-proposal") == receipt
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(CoverageException)) == 1
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == before


@pytest.mark.parametrize("group", ["eat", "play"])
def test_exception_requires_explicit_uncovered_report_for_owned_source(client, planning_sessions, group, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("vendor:vendor1", "must")])
        snapshot_id = session.get(Trip, job.trip_id).current_interest_snapshot_id
    db_session.commit()
    assert accept_exception(client, job, snapshot_id, group=group, status=422)["detail"] == "group_not_reported_uncovered"
    worker(planning_sessions).run_once(job_id=job.job_id)
    db_session.commit()
    assert accept_exception(client, job, snapshot_id, group=group, status=422)["detail"] == "group_not_reported_uncovered"
    result = client.post(f"/api/v2/trips/{job.trip_id}/coverage-exceptions", headers={"X-BL-Owner": "different-owner"},
                         json=body(job, snapshot_id, group=group))
    assert result.status_code == 404


def test_unrelated_source_job_and_stale_snapshot_are_rejected(client, planning_sessions, db_session):
    job, _, snapshot_id = food_only_result(planning_sessions)
    other, _, _ = food_only_result(planning_sessions)
    db_session.commit()
    assert accept_exception(client, job, snapshot_id, source_job_id=str(other.job_id), status=404)["detail"] == "job_not_found"
    assert accept_exception(client, job, uuid4(), status=409)["detail"] == "interest_snapshot_changed"


def test_engine_cannot_forge_a_coverage_exception(planning_sessions):
    job, candidate, _ = food_only_result(planning_sessions)
    with planning_sessions() as session:
        frozen = deepcopy(session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot)
    frozen["planner_input"]["coverage_exceptions"] = [{"exception_id": "invented", "group": "play",
        "interest_snapshot_id": frozen["interest_snapshot_id"], "status": "active"}]
    checked = review(frozen, [{key: row[key] for key in ("activity_id", "date", "start", "end")} for row in candidate.day["activities"]])
    assert not checked["confirmable"]
    assert {row["code"] for row in checked["issues"]} >= {"group_not_covered", "coverage_exceptions_mismatch"}


def test_coverage_exceptions_cannot_make_an_empty_interest_plan_confirmable(planning_sessions):
    job, _, _ = food_only_result(planning_sessions)
    with planning_sessions() as session:
        frozen = deepcopy(session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot)
    exceptions = [{"exception_id": str(uuid4()), "group": group,
        "interest_snapshot_id": frozen["interest_snapshot_id"], "status": "active"} for group in ("play", "eat")]
    frozen["coverage_exceptions"] = exceptions
    frozen["planner_input"]["coverage_exceptions"] = exceptions
    checked = review(frozen, [])
    assert not checked["confirmable"] and any(row["code"] == "no_interest_covered" for row in checked["issues"])
