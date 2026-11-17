import itertools
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from bianliang.jobs.errors import InvalidTransition
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot
from bianliang.jobs.state import transition
from tests.jobs_helpers import job_row, ready_job, ready_trip  # noqa: F401

STATES = ("queued", "preparing", "solving", "reviewing", "succeeded", "failed", "cancelled", "invalidated")
STAGES = ("queued", "preparing", "solving", "reviewing", "succeeded")
LEGAL = {
    "queued": {"preparing", "failed", "cancelled", "invalidated"},
    "preparing": {"solving", "queued", "failed", "cancelled", "invalidated"},
    "solving": {"reviewing", "queued", "failed", "cancelled", "invalidated"},
    "reviewing": {"succeeded", "queued", "failed", "cancelled", "invalidated"},
}


def reach(job, status):
    if status in STAGES:
        for stage in STAGES[1:STAGES.index(status) + 1]:
            transition(job, stage)
    else:
        transition(job, status)


@pytest.mark.parametrize("source,target", list(itertools.product(STATES, repeat=2)))
def test_entire_transition_table(db_session, ready_job, source, target):
    job = job_row(db_session, ready_job)
    reach(job, source)
    db_session.flush()
    if target in LEGAL.get(source, set()):
        event = transition(job, target, reason="lease_expired")
        db_session.flush()
        assert job.status == target and event.from_status == source and event.to_status == target
        assert event in list(db_session.scalars(select(JobEvent).where(JobEvent.job_id == job.job_id)))
    else:
        with pytest.raises(InvalidTransition):
            transition(job, target, reason="lease_expired")
        assert job.status == source


@pytest.mark.parametrize("stage", ["preparing", "solving", "reviewing", "failed", "cancelled", "invalidated"])
def test_business_results_cannot_appear_in_non_successful_transitions(db_session, ready_job, stage):
    job = job_row(db_session, ready_job)
    if stage in {"solving", "reviewing"}:
        reach(job, STAGES[STAGES.index(stage) - 1])
    with pytest.raises(InvalidTransition):
        transition(job, stage, business_result="feasible")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(text("UPDATE planning_jobs SET business_result='feasible' WHERE job_id=:id"), {"id": job.job_id})


def test_requeue_requires_an_explicit_recovery_or_retry_reason(db_session, ready_job):
    job = job_row(db_session, ready_job)
    transition(job, "preparing")
    with pytest.raises(InvalidTransition):
        transition(job, "queued")
    with pytest.raises(InvalidTransition):
        transition(job, "solving", result_ref={"candidate_id": "unexpected"})
    transition(job, "solving")
    transition(job, "reviewing")
    with pytest.raises(InvalidTransition):
        transition(job, "succeeded", business_result="invented_result")


@pytest.mark.parametrize("result", ["need_user_info", "need_facts", "proven_conflict", "not_found_yet", "feasible"])
def test_success_is_independent_of_business_result(db_session, ready_job, result):
    job = job_row(db_session, ready_job)
    reach(job, "reviewing")
    transition(job, "succeeded", business_result=result, result_ref={"report_id": "test-report"})
    db_session.flush()
    assert job.status == "succeeded" and job.business_result == result and job.finished_at is not None


@pytest.mark.parametrize("mutation", [
    "DELETE FROM planning_input_snapshots WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET requirement_revision_no=requirement_revision_no+1 WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot='{}'::jsonb WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot='[]'::jsonb WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot='null'::jsonb WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot='1'::jsonb WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot=NULL WHERE input_snapshot_id=:id",
    "UPDATE planning_input_snapshots SET fact_snapshot='{\"facts\":[]}'::jsonb, expense_revision=1 WHERE input_snapshot_id=:id",
])
def test_planning_input_snapshot_rejects_mutations(db_session, ready_job, mutation):
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(text(mutation), {"id": UUID(ready_job["input"]["input_snapshot_id"])})


def test_fact_snapshot_can_be_filled_exactly_once(db_session, ready_job):
    snapshot_id = UUID(ready_job["input"]["input_snapshot_id"])
    db_session.execute(text("UPDATE planning_input_snapshots SET fact_snapshot='{\"facts\":[]}'::jsonb WHERE input_snapshot_id=:id"),
                       {"id": snapshot_id})
    snapshot = db_session.get(PlanningInputSnapshot, snapshot_id, populate_existing=True)
    assert snapshot.fact_snapshot == {"facts": []}
    for value in ("{}", '{"facts":[1]}', '{"facts":[]}'):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.execute(text("UPDATE planning_input_snapshots SET fact_snapshot=CAST(:value AS jsonb) WHERE input_snapshot_id=:id"),
                               {"id": snapshot_id, "value": value})


@pytest.mark.parametrize("mutation", ["UPDATE job_events SET detail='{}'::jsonb WHERE job_id=:id", "DELETE FROM job_events WHERE job_id=:id"])
def test_job_events_are_append_only(db_session, ready_job, mutation):
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(text(mutation), {"id": UUID(ready_job["job_id"])})
