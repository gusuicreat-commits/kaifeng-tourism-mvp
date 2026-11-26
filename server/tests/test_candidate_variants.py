from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.coverage import source_offer
from bianliang.workspace.models import Trip
from tests.planning_helpers import enqueue
from tests.test_workspace import OWNER


@pytest.fixture
def pair(planning_sessions):
    default_id, money_id = uuid4(), uuid4()
    stages = {"stage_report": [{"name": "route_cost"}], "money_stage_report": [{"name": "known_cost"}]}
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
        job.status = "succeeded"
        job.business_result = "feasible"
        job.result_ref = {"candidate_id": str(default_id), **stages}
        shared = {"trip_id": job.trip_id, "job_id": job.job_id, "input_snapshot_id": job.input_snapshot_id,
                  "status": "confirmable", "day": {}, "interest_outcomes": [], "coverage": {}, "meals": [],
                  "costs": {}, "assumptions": [], "review": {"confirmable": True}, "engine_version": "test",
                  "policy_version": "test", "contract_version": "1", "stop_reason": "optimal", "solve_seconds": 0}
        option = {"candidate_id": str(money_id), "kind": "money", "summary": "少花约 20 元，路上多约 10 分钟。",
                  "action_label": "换成省钱的"}
        money_coverage = {"play": {"participating": True, "covered_items": []}}
        session.add_all([CandidatePlan(candidate_id=money_id, **{**shared, "coverage": money_coverage}, variant="money",
                                       transfer_overrides=[{"from": "a", "to": "b"}]),
                         CandidatePlan(candidate_id=default_id, **shared, tradeoff_options=[option])])
    return job, default_id, money_id, option, stages


def read(client, candidate_id, owner=OWNER):
    return client.get(f"/api/v2/candidates/{candidate_id}", headers=owner)


def test_owner_reads_separate_candidates_with_default_job_result(client, pair):
    job, default_id, money_id, option, stages = pair
    response = client.get(f"/api/v2/planning-jobs/{job.job_id}", headers=OWNER)
    assert response.json()["result_ref"]["candidate_id"] == str(default_id)
    for identity, variant, options, stage in ((default_id, "default", [option], "stage_report"),
                                              (money_id, "money", [], "money_stage_report")):
        response = read(client, identity)
        assert response.status_code == 200
        payload = response.json()
        assert payload["variant"] == variant and payload["confirmable"] and payload["is_current_input"]
        assert payload["tradeoff_options"] == options and payload["stage_report"] == stages[stage]
        assert "transfer_overrides" not in payload
        assert read(client, identity, {"X-BL-Owner": "another-owner"}).status_code == 404


@pytest.mark.parametrize("blocked_by", ["draft", "superseded", "confirmed", "trial", "changed_input"])
def test_variants_link_is_hidden_when_candidate_is_not_confirmable(client, db_session, pair, blocked_by):
    job, default_id, _, _, _ = pair
    if blocked_by == "trial":
        db_session.get(PlanningJob, job.job_id).kind = "trial"
    elif blocked_by == "changed_input":
        db_session.get(Trip, job.trip_id).expense_revision += 1
    else:
        db_session.get(CandidatePlan, default_id).status = blocked_by
    db_session.commit()
    payload = read(client, default_id).json()
    assert payload["confirmable"] is False and payload["tradeoff_options"] == []


def test_candidates_guard_variant_and_link_content_as_immutable(db_session, pair):
    _, default_id, money_id, _, _ = pair
    for identity, update in ((default_id, "variant='other'"), (default_id, "tradeoff_options='[]'"),
                             (money_id, "transfer_overrides='[]'")):
        with pytest.raises(IntegrityError, match="candidate content is immutable"), db_session.begin_nested():
            db_session.execute(text(f"UPDATE candidate_plans SET {update} WHERE candidate_id=:id"), {"id": identity})


def test_coverage_exception_reads_only_default_candidate(db_session, pair):
    job, _, _, _, _ = pair
    with pytest.raises(JobError) as error:
        source_offer(db_session, db_session.get(Trip, job.trip_id), "play", job.job_id)
    assert error.value.body["detail"] == "group_not_reported_uncovered"
