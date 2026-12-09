from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from ortools.sat.python import cp_model
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from bianliang.content import models as content
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.errors import LeaseLost
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import PlannerResult
from bianliang.planner.policy import ENGINE_VERSION
from bianliang.planner.solver import solve
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.planning.transfers import FixtureTransferProvider, UnavailableTransferProvider
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.workspace.models import BasketItem, FactGap, Trip
from tests.conftest import run_command
from tests.planning_helpers import PlanningCatalog, document, enqueue, lunch, prepared, worker
from tests.s3_helpers import change
from tests.test_workspace import OWNER


def outcome(sessions, job_id):
    with sessions() as session:
        return jobs.job_view(session, session.get(PlanningJob, job_id)).model_dump(mode="json")


def candidate(sessions, job_id):
    with sessions() as session:
        return session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job_id))


def never_solve(problem):
    raise AssertionError("Preparation gaps must not enter the engine")


@pytest.mark.parametrize("explicit", [False, True])
def test_planning_uses_default_or_explicit_time_and_transport(planning_sessions, explicit):
    unset = {"state": "unset", "value": None, "strength": None}
    windows = {"default": {"start": "08:00", "end": "19:00"}, "overrides": {}}
    conditions = document(day_windows=windows if explicit else unset, transport_modes=["taxi"] if explicit else unset)
    assert requirements.missing_fields(conditions) == []
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], conditions)
    provider = FixtureTransferProvider(default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    assert outcome(planning_sessions, job.job_id)["business_result"] == "feasible"
    saved = candidate(planning_sessions, job.job_id)
    assert saved.status == "confirmable"
    assert provider.calls and {call[2] for call in provider.calls} == {("taxi",) if explicit else ("walk", "taxi")}
    defaults = [row for row in saved.assumptions if row["code"] in {"default_day_window", "default_transport_modes"}]
    assert defaults == ([] if explicit else [
        {"code": "default_day_window", "detail": "未填写每日时间，按 09:00–21:30 安排"},
        {"code": "default_transport_modes", "detail": "未填写交通方式，按步行和打车安排"},
    ])
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        day = snapshot.fact_snapshot["planner_input"]["days"][0]
        assert (day["window_start"], day["window_end"]) == ((480, 1140) if explicit else (540, 1290))
        assert snapshot.requirement_document["day_windows"]["state"] == ("value" if explicit else "unset")
        assert snapshot.requirement_document["transport_modes"]["state"] == ("value" if explicit else "unset")


def test_worker_publishes_frozen_inputs_candidate_and_coverage_without_changing_basket(planning_sessions):
    selections = [("place:park", "must"), ("program:show1", "want"), ("program:show2", "want"), ("place:otherpark", "backup")]
    with planning_sessions.begin() as session:
        job = enqueue(session, selections, document(meal_authorizations=lunch()))
        basket = [dict(row) for row in session.execute(select(BasketItem.__table__)).mappings()]
    assert worker(planning_sessions).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["status"] == "succeeded" and view["business_result"] == "feasible"
    saved = candidate(planning_sessions, job.job_id)
    assert str(saved.candidate_id) == view["result_ref"]["candidate_id"]
    assert saved.status == "confirmable" and saved.review == {"confirmable": True, "issues": []}
    assert saved.coverage["play"]["covered_items"] == [row[0] for row in selections[:-1]]
    assert not saved.coverage["eat"]["participating"] and saved.coverage["eat"]["covered_items"] == []
    assert saved.interest_outcomes[-1]["status"] == "backup_not_used"
    assert len(saved.interest_outcomes) == len(selections)
    assert saved.engine_version == ENGINE_VERSION and saved.policy_version == "s19-v2" and saved.contract_version == "1"
    assert saved.costs["known_total_minor"] == 0 and saved.costs["unknown_count"]
    assert any(row["origin"] == "system" and row["kind"] == "meal" for row in saved.day["activities"])
    assert saved.meals[0]["satisfied"]
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        assert snapshot.fact_snapshot["planner_input"]["input_snapshot_id"] == str(snapshot.input_snapshot_id)
        assert snapshot.fact_snapshot["facts"]["place"]["park"]["revision"] == 1
        assert snapshot.fact_snapshot["facts"]["place"]["park"]["validation_status"] == "unverified"
        assert [dict(row) for row in session.execute(select(BasketItem.__table__)).mappings()] == basket
        assert session.get(Trip, job.trip_id).current_itinerary_version_id is None


@pytest.mark.parametrize("old_policy,engine", [("s18-v2", "cpsat-s18-1"), ("s19-v1", ENGINE_VERSION)])
def test_new_policy_leaves_legacy_candidate_version_and_schedule_unchanged(planning_sessions, old_policy, engine):
    selections = [("place:park", "must")]
    with planning_sessions.begin() as session:
        old_job = enqueue(session, selections)
        frozen = prepared(session, selections)
        frozen["input_snapshot_id"] = frozen["planner_input"]["input_snapshot_id"] = str(old_job.input_snapshot_id)
        frozen["planner_input"]["policy_version"] = old_policy
        session.get(PlanningInputSnapshot, old_job.input_snapshot_id).fact_snapshot = frozen
    assert worker(planning_sessions).run_once(job_id=old_job.job_id)
    old = candidate(planning_sessions, old_job.job_id)
    assert old.policy_version == old_policy and old.engine_version == engine
    with planning_sessions.begin() as session:
        new_job = enqueue(session, selections, trip_id=old_job.trip_id)
    assert worker(planning_sessions).run_once(job_id=new_job.job_id)
    assert candidate(planning_sessions, new_job.job_id).policy_version == "s19-v2"
    retained = candidate(planning_sessions, old_job.job_id)
    assert (retained.policy_version, retained.engine_version, retained.days) == (old.policy_version, old.engine_version, old.days)


@pytest.mark.parametrize("provider,doc,expected", [
    (UnavailableTransferProvider(), document(), "need_facts"),
    (UnavailableTransferProvider(), document(visit_durations={}), "need_facts"),
])
def test_preparation_gaps_are_recorded_once_and_do_not_create_drafts(planning_sessions, provider, doc, expected):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], doc)
    worker(planning_sessions, provider=provider, engine=never_solve).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["status"] == "succeeded" and view["business_result"] == expected
    assert "candidate_id" not in view["result_ref"]
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        gaps = list(session.scalars(select(FactGap)))
        assert len(gaps) == len(snapshot.fact_snapshot["gaps"]) == len(view["result_ref"]["gaps"])
        assert all(gap.job_ref == str(job.job_id) and gap.input_ref == str(job.input_snapshot_id) for gap in gaps)
        assert {str(gap.gap_id) for gap in gaps} == {gap["gap_id"] for gap in view["result_ref"]["gaps"]}
        assert session.scalar(select(func.count()).select_from(CandidatePlan)) == 0
        assert session.scalar(select(func.count()).select_from(ConflictReport)) == 0


def test_want_gaps_remain_in_conflict_outcomes_and_fact_gaps(planning_sessions):
    with planning_sessions.begin() as session:
        session.execute(content.FoodSupply.__table__.delete())
        job = enqueue(session, [("place:park", "must"), ("food:cake", "want"), ("place:otherpark", "backup")])
    worker(planning_sessions).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["business_result"] == "proven_conflict"
    with planning_sessions() as session:
        report = session.get(ConflictReport, UUID(view["result_ref"]["conflict_report_id"]))
        outcomes = {row["item_id"]: row for row in report.involved["interest_outcomes"]}
        assert outcomes["food:cake"]["status"] == "facts_missing" and outcomes["food:cake"]["reason"] == "supply"
        assert outcomes["place:otherpark"]["status"] == "backup_not_used"
        assert session.scalar(select(FactGap).where(FactGap.field == "supply")).requirement == "advisory"


def test_four_must_conflict_is_saved_with_core_facts_and_no_candidate(planning_sessions):
    selections = [(f"place:{identity}", "must") for identity in ("park", "otherpark", "third", "fourth")]
    with planning_sessions.begin() as session:
        catalog = PlanningCatalog(session)
        for identity in ("third", "fourth"):
            catalog.place(identity)
            catalog.opening(identity)
        doc = document(visit_durations={identity: {"minutes": 135} for identity, _ in selections},
                       day_windows={"default": {"start": "09:00", "end": "17:00"}, "overrides": {}})
        job = enqueue(session, selections, doc)
    worker(planning_sessions).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["business_result"] == "proven_conflict" and candidate(planning_sessions, job.job_id) is None
    with planning_sessions() as session:
        report = session.get(ConflictReport, UUID(view["result_ref"]["conflict_report_id"]))
        assert set(report.involved["items"]) == {identity for identity, _ in selections}
        assert report.explanation_facts["must_min_duration_sum"] == 540
        assert report.explanation_facts["available_window_min"] == 480
        assert report.scope == "本次条件与候选范围" and report.completeness == "proven_for_current_model"
        assert report.explanation_facts["fact_references"]
        assert all(row["status"] == "proven_conflict" for row in report.involved["interest_outcomes"])


def test_unknown_solver_result_is_not_a_conflict(planning_sessions, monkeypatch):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, model: cp_model.UNKNOWN)
    worker(planning_sessions).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["business_result"] == "not_found_yet" and view["result_ref"]["stop_reason"] == "time_limit_no_solution"
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(ConflictReport)) == 0
        assert session.scalar(select(func.count()).select_from(CandidatePlan)) == 0


def test_alternative_engine_omitting_must_is_saved_as_draft_with_review_event(planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])

    def incomplete(problem):
        return PlannerResult(input_snapshot_id=problem.input_snapshot_id, engine_version="fixture-incomplete-engine",
                             policy_version=problem.policy_version, status="feasible", stop_reason="fixture", solve_seconds=0,
                             schedule=[])

    worker(planning_sessions, engine=incomplete).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["business_result"] == "feasible"
    saved = candidate(planning_sessions, job.job_id)
    assert saved.status == "draft" and not saved.review["confirmable"]
    assert any(issue["code"] == "must_not_scheduled" for issue in saved.review["issues"])
    assert saved.interest_outcomes[0]["status"] == "review_rejected"
    assert saved.interest_outcomes[0]["reason"] == "engine_omitted_must"
    assert any(event["detail"].get("reason") == "review_rejected" for event in view["events"])


def test_multi_day_without_overnight_returns_missing_user_info(planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(dates={"start_date": "2026-11-17", "end_date": "2026-11-18"}))
    worker(planning_sessions, engine=never_solve).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["status"] == "succeeded" and view["business_result"] == "need_user_info"
    assert any(need["field"] == "overnights" and need["nights"] == ["2026-11-17"] for need in view["result_ref"]["needs"])


def test_new_candidate_supersedes_old_and_api_rechecks_current_inputs(planning_sessions, client, db_session):
    with planning_sessions.begin() as session:
        first = enqueue(session, [("place:park", "must")])
    worker(planning_sessions).run_once()
    old = candidate(planning_sessions, first.job_id)
    with planning_sessions.begin() as session:
        second = enqueue(session, [], trip_id=first.trip_id)
    worker(planning_sessions).run_once()
    current = candidate(planning_sessions, second.job_id)
    assert candidate(planning_sessions, first.job_id).status == "superseded"
    db_session.expire_all()
    path = f"/api/v2/candidates/{current.candidate_id}"
    response = client.get(path, headers=OWNER)
    assert response.status_code == 200 and response.json()["is_current_input"] and response.json()["confirmable"]
    report = response.json()["stage_report"]
    assert report == outcome(planning_sessions, current.job_id)["result_ref"]["stage_report"]
    assert any(stage["name"] == "route_cost" and stage["status"] == "optimal" for stage in report)
    assert not client.get(f"/api/v2/candidates/{old.candidate_id}", headers=OWNER).json()["confirmable"]
    with planning_sessions.begin() as session:
        trip = session.get(Trip, first.trip_id)
        requirements.patch_requirements(session, first.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
            expected_revision=trip.requirement_revision, changes=[change("pace", "relaxed")]))
    db_session.expire_all()
    response = client.get(path, headers=OWNER)
    assert response.json()["is_current_input"] is False and response.json()["confirmable"] is False
    assert response.json()["review"]["confirmable"] is True
    assert client.get(path, headers={"X-BL-Owner": "other-owner"}).json() == {"detail": "candidate_not_found"}
    assert client.get(f"/api/v2/candidates/{uuid4()}", headers=OWNER).status_code == 404
    assert client.get(path).status_code == 401


def test_candidate_content_is_immutable_but_status_can_change(planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    worker(planning_sessions).run_once()
    saved = candidate(planning_sessions, job.job_id)
    with planning_sessions.begin() as session:
        for statement in ("UPDATE candidate_plans SET day='{}'::jsonb WHERE candidate_id=:id",
                          "UPDATE candidate_plans SET review='{}'::jsonb WHERE candidate_id=:id",
                          "DELETE FROM candidate_plans WHERE candidate_id=:id"):
            with pytest.raises(IntegrityError), session.begin_nested():
                session.execute(text(statement), {"id": saved.candidate_id})
        session.execute(update(CandidatePlan).where(CandidatePlan.candidate_id == saved.candidate_id).values(status="invalidated"))
    assert candidate(planning_sessions, job.job_id).status == "invalidated"


@pytest.mark.parametrize("mutation", ["requirements", "cancel"])
def test_input_changes_and_cancellation_during_solving_publish_no_candidate(planning_database, mutation):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])

    def changed(problem):
        with sessions.begin() as session:
            assert session.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                                       "AND pid<>pg_backend_pid() AND state LIKE 'idle in transaction%'")) == 0
            if mutation == "requirements":
                requirements.patch_requirements(session, job.trip_id, OWNER["X-BL-Owner"], requirement_schemas.PatchRequirements(
                    expected_revision=1, changes=[change("pace", "relaxed")]))
            else:
                jobs.cancel_job(session, job.job_id, OWNER["X-BL-Owner"])
        return solve(problem)

    worker(sessions, engine=changed).run_once()
    view = outcome(sessions, job.job_id)
    assert view["status"] == ("invalidated" if mutation == "requirements" else "cancelled")
    assert view["business_result"] is None and view["result_ref"] is None
    assert candidate(sessions, job.job_id) is None
    with sessions() as session:
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot


def test_lease_recovery_reuses_the_once_frozen_facts(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])

    def lose_lease(problem):
        with sessions.begin() as session:
            session.execute(update(PlanningJob).where(PlanningJob.job_id == job.job_id)
                            .values(lease_expires_at=func.clock_timestamp() - text("INTERVAL '1 second'")))
        raise LeaseLost()

    worker(sessions, engine=lose_lease).run_once()
    with sessions.begin() as session:
        before = deepcopy(session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot)
        session.execute(update(content.OpeningRule).where(content.OpeningRule.place_id == "park").values(closes_at=None, revision=2))
    worker(sessions, provider=UnavailableTransferProvider()).run_once()
    assert outcome(sessions, job.job_id)["business_result"] == "feasible"
    assert candidate(sessions, job.job_id).status == "confirmable"
    with sessions() as session:
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot == before
        assert session.get(PlanningJob, job.job_id).attempt == 2


def test_late_engine_cannot_save_after_a_second_worker_takes_over(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    entered, release = Event(), Event()

    def delayed(problem):
        entered.set()
        assert release.wait(10)
        return solve(problem)

    first = worker(sessions, engine=delayed, worker_id="late")
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(first.run_once)
        try:
            assert entered.wait(10)
            with sessions.begin() as session:
                session.execute(update(PlanningJob).where(PlanningJob.job_id == job.job_id)
                                .values(lease_expires_at=func.clock_timestamp() - text("INTERVAL '1 second'")))
            worker(sessions, worker_id="replacement").run_once()
        finally:
            release.set()
        assert future.result(10)
    assert outcome(sessions, job.job_id)["status"] == "succeeded"
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(CandidatePlan)) == 1


def test_default_cli_handler_uses_unavailable_provider_without_network(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    url = sessions.kw["bind"].url.render_as_string(hide_password=False)
    run_command(["-m", "bianliang.jobs.worker", "--once"], url)
    view = outcome(sessions, job.job_id)
    assert view["status"] == "succeeded" and view["business_result"] == "need_facts"
    assert {gap["field"] for gap in view["result_ref"]["gaps"]} == {"transfer"}


@pytest.mark.parametrize("mode,expected", [("invalid_input", "planner_invalid_input"), ("timeout_error", "handler_failed"),
                                           ("mutated_identity", "handler_failed")])
def test_engine_failures_do_not_become_business_conflicts(planning_sessions, mode, expected, caplog):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    private = "开封市测试小区 3 号楼"

    def invalid(problem):
        if mode == "timeout_error":
            raise TimeoutError(private)
        if mode == "mutated_identity":
            problem.input_snapshot_id = "wrong-snapshot"
            return solve(problem)
        return PlannerResult(input_snapshot_id=problem.input_snapshot_id, engine_version="fixture-invalid",
                             policy_version=problem.policy_version, status="invalid_input", stop_reason="model_invalid", solve_seconds=0)

    worker(planning_sessions, engine=invalid).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["status"] == "failed" and view["error"]["code"] == expected
    assert view["business_result"] is None and candidate(planning_sessions, job.job_id) is None
    # The worker log names the failure type and its code lines, never the exception text, which can carry a
    # traveller's places; only the planner's fixed rejection code is shown.
    logged = [record for record in caplog.records if record.name == "bianliang.jobs.worker" and str(job.job_id) in record.getMessage()]
    assert len(logged) == 1 and not logged[0].exc_info
    kind = {"invalid_input": "InvalidPlannerInput", "timeout_error": "TimeoutError", "mutated_identity": "ValueError"}[mode]
    message = logged[0].getMessage()
    assert kind in message and "bianliang/planning/service.py" in message and private not in message
    assert ("(model_invalid)" in message) == (mode == "invalid_input")


def test_service_database_errors_never_show_values():
    # Request and worker logs print database errors, and the values in them can be a traveller's places. The test
    # database swaps the service engine, so check the one place every service engine is made.
    import bianliang
    from bianliang.accounts.quota import usage_engine
    from bianliang.db import make_engine

    url = "postgresql+psycopg://check@127.0.0.1:1/check"
    assert make_engine(url).hide_parameters and usage_engine(url).hide_parameters
    root = Path(bianliang.__file__).parent
    calls = [f"{path.relative_to(root)}:{number}" for path in sorted(root.rglob("*.py"))
             for number, line in enumerate(path.read_text().splitlines(), 1) if "create_engine(" in line]
    assert len(calls) == 1 and calls[0].startswith("db.py:"), (
        f"Make database engines with bianliang.db.make_engine, which hides values in error text: {calls}")


def test_heartbeat_renews_lease_during_independent_engine_call(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    entered, release = Event(), Event()

    def delayed(problem):
        entered.set()
        assert release.wait(10)
        return solve(problem)

    instance = worker(sessions, engine=delayed, lease_seconds=0.6)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(instance.run_once)
        try:
            assert entered.wait(10)
            with sessions() as session:
                first_heartbeat = session.get(PlanningJob, job.job_id).heartbeat_at
            Event().wait(0.7)
            with sessions() as session:
                row = session.get(PlanningJob, job.job_id)
                assert row.heartbeat_at > first_heartbeat and row.lease_expires_at > session.scalar(select(func.clock_timestamp()))
        finally:
            release.set()
        assert future.result(10)
    assert candidate(sessions, job.job_id).status == "confirmable"


def test_conflict_report_api_checks_owner_and_database_forbids_mutation(planning_sessions, client, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], document(
            day_windows={"default": {"start": "09:00", "end": "10:00"}, "overrides": {}}))
    worker(planning_sessions).run_once()
    ref = outcome(planning_sessions, job.job_id)["result_ref"]["conflict_report_id"]
    path = f"/api/v2/conflict-reports/{ref}"
    db_session.expire_all()
    response = client.get(path, headers=OWNER)
    assert response.status_code == 200 and response.json()["scope"] == "本次条件与候选范围"
    assert client.get(path, headers={"X-BL-Owner": "other"}).json() == {"detail": "conflict_report_not_found"}
    assert client.get(f"/api/v2/conflict-reports/{uuid4()}", headers=OWNER).status_code == 404
    for statement in ("UPDATE conflict_reports SET scope='changed' WHERE report_id=:id",
                      "DELETE FROM conflict_reports WHERE report_id=:id"):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.execute(text(statement), {"id": UUID(ref)})


@pytest.mark.parametrize("include_play", [True, False])
def test_saved_candidate_enforces_coverage_for_participating_groups_only(planning_sessions, include_play):
    selections = [("vendor:vendor1", "want"), ("place:park", "want" if include_play else "backup")]
    with planning_sessions.begin() as session:
        job = enqueue(session, selections, document(day_windows={"default": {"start": "12:00", "end": "13:00"}, "overrides": {}}))
    worker(planning_sessions).run_once()
    saved = candidate(planning_sessions, job.job_id)
    if include_play:
        assert saved is None
        view = outcome(planning_sessions, job.job_id)
        assert view["business_result"] == "proven_conflict"
        with planning_sessions() as session:
            report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
            assert view["result_ref"].get("coverage_exception_offer") == {"group": "play", "allowed": True, "blocking_must_items": []}, report.constraints
    else:
        assert saved.status == "confirmable" and not saved.coverage["play"]["participating"]


def test_cancel_during_long_engine_call_stops_publication(planning_database):
    sessions = planning_database
    with sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    entered, release = Event(), Event()

    def delayed(problem):
        entered.set()
        assert release.wait(10)
        return solve(problem)

    instance = worker(sessions, engine=delayed, lease_seconds=1.5)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(instance.run_once)
        try:
            assert entered.wait(10)
            with sessions.begin() as session:
                jobs.cancel_job(session, job.job_id, OWNER["X-BL-Owner"])
            Event().wait(0.6)
        finally:
            release.set()
        assert future.result(10)
    assert outcome(sessions, job.job_id)["status"] == "cancelled"
    assert candidate(sessions, job.job_id) is None
