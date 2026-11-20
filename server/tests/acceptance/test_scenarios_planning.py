from copy import deepcopy
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select

from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.models import CandidatePlan
from bianliang.planning.review import review
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.itinerary_helpers import confirm, confirm_body, generate, lifecycle, post_event, s6_candidate
from tests.planning_helpers import DAY, at, document, enqueue, worker
from tests.s3_helpers import change
from tests.test_planner import activity, problem
from tests.test_replan_s10 import accept, conflict, proposal_body, replan, saved_candidate
from tests.test_workspace import OWNER


def test_replaced_engine_reuses_immutable_input_and_preserves_versioned_history(planning_sessions):
    def engine_a(problem):
        return solve(problem).model_copy(update={"engine_version": "acceptance-engine-a"})

    def engine_b(problem):
        return solve(problem).model_copy(update={"engine_version": "acceptance-engine-b"})

    with planning_sessions.begin() as session:
        first_job = enqueue(session, [("place:park", "must"), ("vendor:vendor1", "must")])
    assert worker(planning_sessions, engine=engine_a).run_once(job_id=first_job.job_id)
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, first_job.input_snapshot_id).fact_snapshot
        before = deepcopy(snapshot)
        first = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == first_job.job_id))
        original_content = deepcopy(first.day)
        original = deepcopy(snapshot["planner_input"])
        for engine in (engine_a, engine_b):
            result = engine(PlannerInput.model_validate(original))
            assert result.status == "feasible" and result.input_snapshot_id == original["input_snapshot_id"]
            assert review(snapshot, result.schedule)["confirmable"]
        assert snapshot == before and snapshot["planner_input"] == original
    with planning_sessions.begin() as session:
        second_job = enqueue(session, [], trip_id=first_job.trip_id)
    assert worker(planning_sessions, engine=engine_b).run_once(job_id=second_job.job_id)
    with planning_sessions() as session:
        second = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == second_job.job_id))
        first = session.get(CandidatePlan, first.candidate_id)
        assert first.engine_version == "acceptance-engine-a" and second.engine_version == "acceptance-engine-b"
        assert first.policy_version == second.policy_version == original["policy_version"]
        assert first.contract_version == second.contract_version == "1"
        assert first.status == "superseded" and second.status == "confirmable"
        assert first.day == original_content
        assert session.get(PlanningInputSnapshot, first_job.input_snapshot_id).fact_snapshot == before


def test_group_ranks_allow_lower_rank_to_execute_first_without_dropping_must():
    request = problem([
        activity("play-first", earliest_start=900, latest_end=960),
        activity("play-second", earliest_start=540, latest_end=600),
        activity("eat-first", earliest_start=960, latest_end=1020),
        activity("eat-second", earliest_start=600, latest_end=660),
    ], participating_groups=["play", "eat"])
    for item, rank in zip(request.interests, (1, 2, 1, 2)):
        item.rank = rank
        if item.item_id.startswith("eat"):
            item.group, item.item_type = "eat", "vendor"
    result = solve(request)
    assert result.status == "feasible"
    assert [row.activity_id for row in sorted(result.schedule, key=lambda row: row.start)] == [
        "play-second", "eat-second", "play-first", "eat-first"]


def test_food_focus_optimizes_competing_wants_after_both_groups_and_musts():
    request = problem([activity(name) for name in ("play-must", "eat-must", "play-want", "eat-want")],
                      priorities={"play-want": "want", "eat-want": "want"}, participating_groups=["play", "eat"],
                      pace="more", play_eat_focus="eat")
    request.day.window_end = 720
    for item in request.interests:
        if item.priority == "want":
            item.rank = 1
        if item.item_id.startswith("eat"):
            item.group, item.item_type = "eat", "vendor"
    result = solve(request)
    assert result.status == "feasible"
    assert {row.activity_id for row in result.schedule} == {"play-must", "eat-must", "eat-want"}


def test_completed_play_and_eat_only_return_without_repeating_interests(client, planning_sessions, db_session, monkeypatch):
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)
    candidate = generate(planning_sessions, selections=[("place:park", "must"), ("vendor:vendor1", "must")])
    db_session.commit()
    formal = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    lifecycle(client, candidate.trip_id, "start")
    completed_rows = []
    for version, activity_row in enumerate(candidate.day["activities"]):
        end = activity_row["end"] - 5
        completed_at = at("00:00") + timedelta(minutes=end)
        post_event(client, candidate, activity_row["activity_id"], "completed", version=version, occurred_at=completed_at.isoformat())
        completed_rows.append({**activity_row, "end": end})
    job = replan(planning_sessions, candidate.trip_id, anchor="17:00", location={"place_id": "restaurant1"})
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable"
    assert saved.day["activities"] == completed_rows
    assert saved.coverage["play"]["covered_items"] == ["place:park"]
    assert saved.coverage["eat"]["covered_items"] == ["vendor:vendor1"]
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        assert snapshot["activities"] == [] and snapshot["planner_input"]["interests"] == []
        assert str(session.get(Trip, candidate.trip_id).current_itinerary_version_id) == formal


def test_individually_feasible_adjustments_are_combined_then_recomputed(client, planning_sessions, db_session):
    from bianliang.workflow.models import ChangeProposal
    from bianliang.planning.models import ConflictReport

    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], document(
            day_windows={"default": {"start": "09:00", "end": "17:00"}, "overrides": {}},
            visit_durations={"place:park": {"minutes": 250}, "place:otherpark": {"minutes": 240}}))
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        report = session.scalar(select(ConflictReport).where(ConflictReport.job_id == job.job_id))
        proposals = list(session.scalars(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report.report_id)))
        first = next(row for row in proposals if row.payload.get("end") == "17:30")
        second = next(row for row in proposals if row.payload.get("adjustment") == "shorten_stay" and row.trial_job_id)
    for row in (first, second):
        assert row.trial_job_id and worker(planning_sessions).run_once(job_id=row.trial_job_id)
    db_session.expire_all()
    for row in (first, second):
        assert db_session.get(ChangeProposal, row.proposal_id).validation_status == "verified_feasible"
    result = accept(client, first, body=proposal_body(first, combine_with=[str(second.proposal_id)]))
    assert result["combination_validation"] == "组合未单独验证"
    with planning_sessions() as session:
        assert session.get(Trip, job.trip_id).current_itinerary_version_id is None
    combined_id = UUID(result["job_id"])
    assert worker(planning_sessions).run_once(job_id=combined_id)
    with planning_sessions() as session:
        combined = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == combined_id))
        assert combined and combined.status == "confirmable" and combined.review["confirmable"]
        frozen = session.get(PlanningInputSnapshot, combined.input_snapshot_id).fact_snapshot
        assert frozen["document"]["day_windows"]["value"]["overrides"][str(DAY)]["end"] == "17:30"
        assert frozen["document"]["visit_durations"]["value"][second.payload["item_id"]]["minutes"] == second.payload["minutes"]
        assert review(frozen, [{key: row[key] for key in ("activity_id", "date", "start", "end")}
                               for row in combined.day["activities"]])["confirmable"]
        assert session.get(Trip, job.trip_id).current_itinerary_version_id is None


def test_accepted_must_to_backup_recomputes_without_using_backup_and_keeps_snapshot(client, planning_sessions, db_session):
    job, _, proposals = conflict(planning_sessions)
    selected = next(row for row in proposals if row.payload["adjustment"] == "downgrade_must" and row.payload["priority"] == "backup")
    trip = db_session.get(Trip, job.trip_id)
    old = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    original_entries = deepcopy(old.entries)
    result = accept(client, selected)
    new_snapshot = UUID(result["snapshot"]["snapshot_id"])
    assert new_snapshot != old.snapshot_id
    assert worker(planning_sessions).run_once(job_id=UUID(result["job_id"]))
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == UUID(result["job_id"])))
        assert candidate.status == "confirmable"
        assert all(selected.payload["item_id"] not in row["satisfies_items"] for row in candidate.day["activities"])
        assert session.get(InterestSnapshot, old.snapshot_id).entries == original_entries
        assert session.get(Trip, job.trip_id).current_itinerary_version_id is None


def test_budget_change_during_solving_invalidates_job_and_previous_preview(client, s6_candidate, planning_sessions, db_session):
    candidate = s6_candidate
    formal = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    old_preview = generate(planning_sessions, trip_id=candidate.trip_id)
    with planning_sessions.begin() as session:
        job = enqueue(session, [], trip_id=candidate.trip_id)

    def budget_changed(problem):
        response = client.patch(f"/api/v2/trips/{candidate.trip_id}/requirements", headers=OWNER, json={
            "expected_revision": 1, "changes": [change("budget", {"amount_minor": 50000, "currency": "CNY",
                                            "per": "group", "period": "trip", "mode": "total"}, strength="hard")]})
        assert response.status_code == 200, response.text
        return solve(problem)

    assert worker(planning_sessions, engine=budget_changed).run_once(job_id=job.job_id)
    view = client.get(f"/api/v2/planning-jobs/{job.job_id}", headers=OWNER).json()
    assert view["status"] == "invalidated" and not view["is_current_input"] and view["result_ref"] is None
    response = client.post(f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm", headers=OWNER,
                           json=confirm_body(old_preview, base=formal))
    assert response.status_code == 409 and response.json() == {"detail": "inputs_changed", "kind": "version_conflict"}
    assert db_session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)) is None
    assert client.get(f"/api/v2/trips/{candidate.trip_id}", headers=OWNER).json()["current_itinerary_version_id"] == formal
