import os
import selectors
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event, Lock

import pytest
from sqlalchemy import func, select, text, update

from bianliang.expenses import schemas as expense_schemas, service as expenses
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.errors import LeaseLost, RetryableJobError
from bianliang.jobs.handlers import HandlerOutcome, HandlerRegistry
from bianliang.jobs.models import JobEvent, PlanningJob
from bianliang.jobs.state import transition
from bianliang.jobs.worker import JobContext, Worker
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.workspace import schemas as workspace_schemas, service as workspace
from bianliang.workspace.models import Trip
from tests.conftest import SERVER, run_command
from tests.jobs_helpers import concurrent_workspace, jobs_workspace  # noqa: F401
from tests.s3_helpers import change
from tests.test_workspace import BASE, OWNER
from tests.test_workspace_concurrency import concurrent_requests


def worker(sessions, handler=None, **kwargs):
    handlers = HandlerRegistry()
    if handler is not None:
        handlers.register("plan", handler)
    return Worker(sessions, handlers=handlers, **kwargs)


def finish(ctx, reference="test-result", result="feasible"):
    ctx.advance("solving")
    ctx.advance("reviewing")
    return HandlerOutcome(business_result=result, result_ref={"candidate_id": reference})


def view(sessions, job_id):
    with sessions() as session:
        return jobs.job_view(session, session.get(PlanningJob, job_id)).model_dump(mode="json")


def expire(sessions, job_id):
    with sessions.begin() as session:
        session.execute(update(PlanningJob).where(PlanningJob.job_id == job_id)
                        .values(lease_expires_at=func.clock_timestamp() - text("INTERVAL '1 second'")))


def due(sessions, job_id):
    with sessions.begin() as session:
        session.execute(update(PlanningJob).where(PlanningJob.job_id == job_id)
                        .values(not_before=func.clock_timestamp() - text("INTERVAL '1 second'")))


def test_two_workers_execute_one_job_once_and_do_not_hold_handler_transactions(jobs_workspace):
    sessions, trip_id, job_id = jobs_workspace
    start, entered, release, guard = Barrier(2), Event(), Event(), Lock()
    calls = []

    def handler(ctx):
        assert ctx.input_snapshot.requirement_document["party"]["value"]["size"] == 2
        with sessions.begin() as session:
            session.execute(select(Trip).where(Trip.trip_id == trip_id).with_for_update(nowait=True))
            session.execute(select(PlanningJob).where(PlanningJob.job_id == job_id).with_for_update(nowait=True))
            idle = session.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                                       "AND pid<>pg_backend_pid() AND state LIKE 'idle in transaction%'"))
            assert idle == 0
        with guard:
            calls.append(ctx.job.job_id)
        entered.set()
        assert release.wait(10)
        return finish(ctx)

    def run(instance):
        start.wait(10)
        return instance.run_once()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run, worker(sessions, handler, worker_id=name)) for name in ("first", "second")]
        try:
            assert entered.wait(10)
            assert view(sessions, job_id)["status"] == "preparing"
        finally:
            release.set()
        assert sorted(future.result(10) for future in futures) == [False, True]
    assert calls == [job_id]
    result = view(sessions, job_id)
    assert result["status"] == "succeeded" and result["attempt"] == 1
    assert [event["to_status"] for event in result["events"]] == ["queued", "preparing", "solving", "reviewing", "succeeded"]
    with sessions() as session:
        trip = session.get(Trip, trip_id)
        assert trip.lifecycle == "draft" and trip.current_itinerary_version_id is None


def test_claim_skips_a_locked_job(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    with ThreadPoolExecutor(max_workers=1) as executor:
        with sessions.begin() as session:
            session.execute(select(PlanningJob).where(PlanningJob.job_id == job_id).with_for_update())
            future = executor.submit(worker(sessions).claim)
            try:
                result = future.result(3)
            finally:
                session.rollback()
        assert result is None
    assert view(sessions, job_id)["attempt"] == 0


def test_real_process_exit_after_claim_is_recovered_after_lease_expiry(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    url = sessions.kw["bind"].url.render_as_string(hide_password=False)
    run_command(["-c", "from bianliang.jobs.worker import Worker; Worker(worker_id='exited-process', lease_seconds=0.02).claim()"], url)
    first = view(sessions, job_id)
    assert first["status"] == "preparing" and first["attempt"] == 1
    Event().wait(0.03)
    assert worker(sessions, finish, worker_id="replacement").run_once()
    result = view(sessions, job_id)
    assert result["status"] == "succeeded" and result["attempt"] == 2
    expired = next(event for event in result["events"] if event["detail"].get("reason") == "lease_expired")
    assert expired["from_status"] == "preparing" and expired["to_status"] == "queued"
    assert expired["detail"]["previous_owner"] == "exited-process"
    assert expired["detail"]["attempt"] == 1


def test_repeated_lease_loss_eventually_fails_with_max_attempts(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    instance = worker(sessions)
    for attempt in range(1, 4):
        claim = instance.claim()
        assert claim.attempt == attempt
        expire(sessions, job_id)
    assert instance.claim() is None
    result = view(sessions, job_id)
    assert result["status"] == "failed" and result["attempt"] == 4
    assert result["error"]["code"] == "lease_expired_max_attempts"
    assert len([event for event in result["events"] if event["detail"].get("reason") == "lease_expired"]) == 3


@pytest.mark.parametrize("mutation", ["interests", "requirements", "expenses", "unhooked_input_change", "cancel"])
def test_results_are_archived_but_not_published_after_inputs_change_or_cancel(jobs_workspace, mutation):
    sessions, trip_id, job_id = jobs_workspace

    def handler(ctx):
        ctx.advance("solving")
        with sessions.begin() as session:
            if mutation == "interests":
                workspace.put_item(session, trip_id, OWNER["X-BL-Owner"], "second", workspace_schemas.BasketItemWrite(expected_revision=1))
                workspace.confirm_interests(session, trip_id, OWNER["X-BL-Owner"], 2)
            elif mutation == "requirements":
                requirements.patch_requirements(session, trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
                    expected_revision=1, changes=[change("party", {"size": 5})],
                ))
            elif mutation == "expenses":
                expenses.record_expense(session, trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
                    expected_expense_revision=0, kind="payment", amount_minor=100, currency="CNY",
                    category="food", payment_scope="full", provenance={"channel": "text"},
                ))
            elif mutation == "unhooked_input_change":
                trip = session.scalar(select(Trip).where(Trip.trip_id == trip_id).with_for_update())
                trip.expense_revision += 1
            else:
                _, status = jobs.cancel_job(session, job_id, OWNER["X-BL-Owner"])
                assert status == 202
        if mutation != "unhooked_input_change":
            assert ctx.should_stop()
        ctx.advance("reviewing")
        return HandlerOutcome(business_result="feasible", result_ref={"candidate_id": "discarded"})

    worker(sessions, handler).run_once()
    result = view(sessions, job_id)
    assert result["status"] == ("cancelled" if mutation == "cancel" else "invalidated")
    assert result["result_ref"] is None and result["business_result"] is None
    assert result["events"][-1]["detail"]["discarded_result"] == {
        "business_result": "feasible", "result_ref": {"candidate_id": "discarded"},
    }
    if mutation != "cancel":
        assert result["invalidated_reason"] == "inputs_changed" and not result["is_current_input"]
    with sessions() as session:
        trip = session.get(Trip, trip_id)
        assert trip.current_itinerary_version_id is None and trip.requirement_revision >= 1


@pytest.mark.parametrize("same_worker_id", [False, True])
def test_replaced_worker_late_result_is_fenced_without_even_an_event(jobs_workspace, same_worker_id):
    sessions, _, job_id = jobs_workspace
    entered, release = Event(), Event()

    def late_handler(ctx):
        entered.set()
        assert release.wait(10)
        return HandlerOutcome(business_result="feasible", result_ref={"candidate_id": "late-result"})

    old = worker(sessions, late_handler, worker_id="old")
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(old.run_once)
        try:
            assert entered.wait(10)
            expire(sessions, job_id)
            replacement = worker(sessions, lambda ctx: finish(ctx, "new-result"), worker_id="old" if same_worker_id else "new")
            assert replacement.run_once()
            before = view(sessions, job_id)
        finally:
            release.set()
        future.result(10)
    assert view(sessions, job_id) == before
    assert before["result_ref"] == {"candidate_id": "new-result"} and before["attempt"] == 2
    assert "late-result" not in str(before)


def test_expired_worker_cannot_renew_or_submit_without_a_takeover(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    instance = worker(sessions)
    claim = instance.claim()
    ctx = JobContext(instance, claim)
    expire(sessions, job_id)
    assert ctx.should_stop()
    with pytest.raises(LeaseLost):
        ctx.heartbeat()
    before = view(sessions, job_id)
    instance._finish(claim, outcome=HandlerOutcome(business_result="feasible", result_ref={"id": "expired"}))
    assert view(sessions, job_id) == before


def test_heartbeat_and_same_stage_advance_renew_without_duplicate_events(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    instance = worker(sessions, lease_seconds=30)
    ctx = JobContext(instance, instance.claim())
    with sessions.begin() as session:
        session.execute(update(PlanningJob).where(PlanningJob.job_id == job_id)
                        .values(lease_expires_at=func.clock_timestamp() + text("INTERVAL '2 seconds'")))
    ctx.heartbeat()
    ctx.advance("preparing")
    assert not ctx.should_stop()
    with sessions() as session:
        job = session.get(PlanningJob, job_id)
        assert job.lease_expires_at - job.heartbeat_at == timedelta(seconds=30)
        assert job.lease_expires_at > datetime.now(UTC) + timedelta(seconds=25)
        assert session.scalar(select(func.count()).select_from(JobEvent)) == 2


def test_retryable_failure_backs_off_then_reclaims_with_incremented_attempt(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    calls = []

    def handler(ctx):
        calls.append(ctx.job.attempt)
        if ctx.job.attempt == 1:
            raise RetryableJobError("private transient failure")
        return finish(ctx)

    instance = worker(sessions, handler)
    before = datetime.now(UTC)
    assert instance.run_once()
    result = view(sessions, job_id)
    assert result["status"] == "queued" and result["error"]["retryable"]
    with sessions() as session:
        job = session.get(PlanningJob, job_id)
        assert job.not_before >= before + timedelta(seconds=2)
        assert job.lease_owner is None and job.lease_expires_at is None
    assert instance.claim() is None
    due(sessions, job_id)
    assert instance.run_once()
    result = view(sessions, job_id)
    assert calls == [1, 2] and result["attempt"] == 2 and result["status"] == "succeeded"
    assert result["error"] is None


def test_retryable_failure_stops_at_max_attempts(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    with sessions.begin() as session:
        session.get(PlanningJob, job_id).max_attempts = 2

    def fail(ctx):
        raise RetryableJobError()

    instance = worker(sessions, fail)
    instance.run_once()
    due(sessions, job_id)
    instance.run_once()
    result = view(sessions, job_id)
    assert result["status"] == "failed" and result["attempt"] == 2 and result["error"]["retryable"]
    assert instance.claim() is None


@pytest.mark.parametrize("retryable", [False, True])
def test_handler_exception_messages_never_expose_connections_or_environment(jobs_workspace, monkeypatch, retryable):
    sessions, _, job_id = jobs_workspace
    marker = "synthetic-secret-value"
    monkeypatch.setenv("BL_TEST_PRIVATE_VALUE", marker)

    def fail(ctx):
        message = "postgresql+psycopg://username:private@localhost/database " + os.environ["BL_TEST_PRIVATE_VALUE"]
        raise (RetryableJobError(message) if retryable else RuntimeError(message))

    worker(sessions, fail).run_once()
    result = view(sessions, job_id)
    assert result["status"] == ("queued" if retryable else "failed")
    assert result["error"]["retryable"] is retryable
    assert marker not in str(result) and "postgresql" not in str(result) and "username" not in str(result)


def test_missing_handler_fails_without_fabricating_results(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    assert worker(sessions).run_once()
    result = view(sessions, job_id)
    assert result["status"] == "failed" and result["error"]["code"] == "handler_not_registered"
    assert result["error"]["retryable"] is False and result["result_ref"] is None
    assert result["business_result"] is None


@pytest.mark.parametrize("result", ["need_user_info", "need_facts", "proven_conflict", "not_found_yet", "feasible"])
def test_worker_preserves_each_business_outcome_without_touching_itinerary(jobs_workspace, result):
    sessions, trip_id, job_id = jobs_workspace
    worker(sessions, lambda ctx: finish(ctx, result=result)).run_once()
    result_view = view(sessions, job_id)
    assert result_view["status"] == "succeeded" and result_view["business_result"] == result
    with sessions() as session:
        trip = session.get(Trip, trip_id)
        assert trip.current_itinerary_version_id is None
        assert jobs.latest_job_view(session, trip)["business_result"] == result


@pytest.mark.parametrize("kind", ["skip_stage", "invalid_outcome"])
def test_handler_contract_violations_fail(jobs_workspace, kind):
    sessions, _, job_id = jobs_workspace

    def handler(ctx):
        if kind == "invalid_outcome":
            return {"business_result": "invented"}
        return HandlerOutcome(business_result="feasible")

    worker(sessions, handler).run_once()
    result = view(sessions, job_id)
    assert result["status"] == "failed" and result["error"]["code"] == "handler_failed"
    assert result["error"]["retryable"] is False


def test_changed_inputs_after_success_keep_terminal_history_but_mark_it_stale(jobs_workspace):
    sessions, trip_id, job_id = jobs_workspace
    worker(sessions, finish).run_once()
    before = view(sessions, job_id)
    with sessions.begin() as session:
        requirements.patch_requirements(session, trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
            expected_revision=1, changes=[change("party", {"size": 3})],
        ))
    after = view(sessions, job_id)
    assert after == {**before, "is_current_input": False}


def test_unconfirmed_basket_change_keeps_the_frozen_confirmed_interests_valid(jobs_workspace):
    sessions, trip_id, job_id = jobs_workspace

    def handler(ctx):
        with sessions.begin() as session:
            workspace.put_item(session, trip_id, OWNER["X-BL-Owner"], "second", workspace_schemas.BasketItemWrite(expected_revision=1))
        assert not ctx.should_stop()
        return finish(ctx)

    worker(sessions, handler).run_once()
    result = view(sessions, job_id)
    assert result["status"] == "succeeded" and result["is_current_input"]


def test_concurrent_creation_serializes_by_trip_and_reuses_the_active_job(jobs_workspace):
    sessions, trip_id, _ = jobs_workspace
    responses = concurrent_requests(sessions, [("POST", f"{BASE}/{trip_id}/planning-jobs",
        {"kind": "initial", "idempotency_key": key}) for key in ("second", "third")])
    assert [response.status_code for response in responses] == [200, 200]
    assert len({response.json()["job"]["job_id"] for response in responses}) == 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == 1


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_new_jobs_create_exactly_one_queue_entry(jobs_workspace, same_key):
    sessions, trip_id, job_id = jobs_workspace
    with sessions.begin() as session:
        transition(session.get(PlanningJob, job_id), "failed")
    responses = concurrent_requests(sessions, [("POST", f"{BASE}/{trip_id}/planning-jobs",
        {"kind": "initial", "idempotency_key": key}) for key in ("second", "second" if same_key else "third")])
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert len({response.json()["job"]["job_id"] for response in responses}) == 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == 2


@pytest.mark.parametrize("mutation", ["interests", "requirements", "expenses"])
def test_input_change_and_job_invalidation_rollback_together(jobs_workspace, mutation):
    sessions, trip_id, job_id = jobs_workspace
    before = view(sessions, job_id)
    with pytest.raises(RuntimeError, match="rollback"):
        with sessions.begin() as session:
            if mutation == "interests":
                workspace.put_item(session, trip_id, OWNER["X-BL-Owner"], "second", workspace_schemas.BasketItemWrite(expected_revision=1))
                workspace.confirm_interests(session, trip_id, OWNER["X-BL-Owner"], 2)
            elif mutation == "requirements":
                requirements.patch_requirements(session, trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
                    expected_revision=1, changes=[change("party", {"size": 3})],
                ))
            else:
                expenses.record_expense(session, trip_id, OWNER["X-BL-Owner"], expense_schemas.ExpenseWrite(
                    expected_expense_revision=0, kind="payment", amount_minor=100, currency="CNY",
                    category="food", payment_scope="full", provenance={"channel": "text"},
                ))
            assert session.get(PlanningJob, job_id).status == "invalidated"
            raise RuntimeError("rollback")
    assert view(sessions, job_id) == before


def test_invalidation_refreshes_current_trip_in_a_reused_session(jobs_workspace):
    sessions, trip_id, job_id = jobs_workspace
    with sessions() as cached_session:
        cached_trip = cached_session.get(Trip, trip_id)
        assert cached_trip.requirement_revision == 1
        with sessions.begin() as session:
            requirements.patch_requirements(session, trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
                expected_revision=1, changes=[change("party", {"size": 3})],
            ))
            new_job, _ = jobs.create_job(session, trip_id, OWNER["X-BL-Owner"], job_schemas.CreateJob(
                kind="initial", idempotency_key="second",
            ))
        jobs.invalidate_stale_jobs(cached_session, trip_id, "inputs_changed")
        cached_session.commit()
        assert cached_trip.requirement_revision == 2
    assert view(sessions, job_id)["status"] == "invalidated"
    assert view(sessions, new_job.job_id)["status"] == "queued"


def test_worker_cli_once_runs_in_independent_process(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    url = sessions.kw["bind"].url.render_as_string(hide_password=False)
    run_command(["-m", "bianliang.jobs.worker", "--once", "--worker-id", "cli", "--lease-seconds", "2", "--poll-seconds", "0.1"], url)
    result = view(sessions, job_id)
    assert result["status"] == "succeeded" and result["business_result"] == "need_user_info"
    assert any(need["field"] == "overnights" for need in result["result_ref"]["needs"])


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_worker_signal_leaves_executing_job_for_lease_recovery(jobs_workspace, stop_signal):
    sessions, _, job_id = jobs_workspace
    code = """
import time
from bianliang.jobs.handlers import HandlerOutcome, registry
from bianliang.jobs.worker import main
def handler(ctx):
    print('handler-running', flush=True)
    while not ctx.should_stop():
        time.sleep(0.02)
    return HandlerOutcome(business_result='not_found_yet')
registry.register('plan', handler)
main()
"""
    url = sessions.kw["bind"].url.render_as_string(hide_password=False)
    env = dict(os.environ, BL_DATABASE_URL=url, PYTHONDONTWRITEBYTECODE="1")
    process = subprocess.Popen([sys.executable, "-c", code, "--worker-id", "signalled", "--lease-seconds", "60"],
                               cwd=SERVER, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10)
        assert process.stdout.readline().strip() == "handler-running"
        process.send_signal(stop_signal)
        _, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
    result = view(sessions, job_id)
    assert result["status"] == "preparing" and result["attempt"] == 1
    assert result["result_ref"] is None and result["error"] is None
    expire(sessions, job_id)
    assert worker(sessions, finish).run_once()
    assert view(sessions, job_id)["status"] == "succeeded"


def test_stopping_worker_does_not_claim_more_jobs(jobs_workspace):
    sessions, _, job_id = jobs_workspace
    instance = worker(sessions, finish)
    instance.request_stop()
    assert instance.claim() is None and not instance.run_once()
    assert view(sessions, job_id)["attempt"] == 0
