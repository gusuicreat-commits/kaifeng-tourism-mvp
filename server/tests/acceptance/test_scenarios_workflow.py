from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.expenses.models import ExpenseRecord
from bianliang.jobs.models import PlanningJob
from bianliang.requirements.service import current_document
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.assistant_helpers import accept, interest, req, search_catalog, send
from tests.itinerary_helpers import confirm, generate, s6_candidate
from tests.planning_helpers import document, enqueue, lunch, worker
from tests.test_multiday_costs import BUDGET, record_payment
from tests.test_replan_s10 import conflict
from tests.test_workspace import OWNER


def test_spoken_nonspicy_requirement_keeps_unknown_vendor_as_fact_gap(client, planning_sessions, planning_catalog, db_session):
    from bianliang.content.models import Vendor

    db_session.get(Vendor, "vendor1").spiciness = None
    job = enqueue(db_session, [("vendor:vendor1", "must")])
    db_session.commit()
    result, _ = send(client, {"requirement_changes": [req("spiciness", {"max": "none"}, "不吃辣", strength="hard")],
                             "planning_request": True}, text="不吃辣，重新规划", trip=job.trip_id)
    assert result["stop_reason"] == "final" and result["job"]["job_id"] != str(job.job_id)
    assert worker(planning_sessions).run_once(job_id=UUID(result["job"]["job_id"]))
    view = client.get(f"/api/v2/planning-jobs/{result['job']['job_id']}", headers=OWNER).json()
    assert view["business_result"] == "need_facts"
    assert any(row["field"] == "diet_unverified" and row["requirement"] == "blocking" for row in view["result_ref"]["gaps"])
    assert client.get(f"/api/v2/trips/{job.trip_id}", headers=OWNER).json()["current_itinerary_version_id"] is None


def test_spoken_demotion_preserves_old_snapshot_and_formal_until_new_confirmation(client, s6_candidate, planning_sessions, db_session, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: datetime.fromisoformat("2026-11-16T09:00:00+08:00"))
    candidate = s6_candidate
    formal = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    trip = db_session.get(Trip, candidate.trip_id)
    original = db_session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    result, _ = send(client, {"interest_changes": [interest("change_priority", "place:park", "改为候补", priority="backup")]},
                     trip=candidate.trip_id, text="这个景区改为候补")
    assert not result["proposals"]
    updated = db_session.get(InterestSnapshot, UUID(result["versions"]["interest_snapshot_id"]))
    assert updated.snapshot_id != original.snapshot_id
    assert next(row for row in updated.entries if row["item_id"] == "place:park")["priority"] == "backup"
    assert next(row for row in db_session.get(InterestSnapshot, original.snapshot_id).entries if row["item_id"] == "place:park")["priority"] == "must"
    resumed, _ = send(client, {"planning_request": True}, trip=trip.trip_id, text="按新兴趣重新规划")
    assert resumed["job"]["is_current_input"]
    assert resumed["job"]["kind"] == "replan" and result["job"]["job_id"] == resumed["job"]["job_id"]
    assert worker(planning_sessions).run_once(job_id=UUID(resumed["job"]["job_id"]))
    assert client.get(f"/api/v2/trips/{trip.trip_id}", headers=OWNER).json()["current_itinerary_version_id"] == formal


def test_direct_interest_and_group_acceptance_save_equivalent_plan_inputs(client, planning_sessions, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: datetime.fromisoformat("2026-11-16T09:00:00+08:00"))
    candidates = [generate(planning_sessions), generate(planning_sessions)]
    results = []
    for grouped, candidate in zip((False, True), candidates):
        formal = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
        quote = "把另一个景区加入想去"
        raw = {"interest_changes": [interest(item="place:otherpark", quote=quote)]}
        text = quote
        if grouped:
            text = "如果上午有节目，" + quote
            raw["groups"] = [{"group_key": "conditional-add",
                "premise": {"kind": "session_exists", "item_id": "program:show1", "date": "2026-11-17",
                            "window_start": "09:00", "window_end": "11:00"},
                "actions": [{"kind": "interest_changes", "index": 0}]}]
        response, _ = send(client, script=[search_catalog("otherpark"), raw], text=text, trip=candidate.trip_id)
        if grouped:
            receipt = accept(client, response["proposals"][0])
            assert accept(client, response["proposals"][0], status=409)["detail"] == "proposal_not_open"
            job_id, snapshot_id = receipt["job_id"], receipt["snapshot"]["snapshot_id"]
        else:
            assert not response["proposals"]
            job_id, snapshot_id = response["job"]["job_id"], response["versions"]["interest_snapshot_id"]
        with planning_sessions() as session:
            trip = session.get(Trip, candidate.trip_id)
            assert str(trip.current_itinerary_version_id) == formal
            snapshot = session.get(InterestSnapshot, UUID(snapshot_id))
            expression = next(row["expression"] for row in snapshot.entries if row["item_id"] == "place:otherpark")
            assert expression.pop("channel") == ("card" if grouped else "text")
            jobs = session.scalars(select(PlanningJob).where(PlanningJob.trip_id == candidate.trip_id,
                                                            PlanningJob.kind == "replan")).all()
            job, = jobs
            assert str(job.job_id) == job_id
            results.append((snapshot.entries, job.scope, job.status))
    assert results[0] == results[1]


def test_spoken_remaining_budget_binds_existing_payments_and_never_resets_on_replan(
        client, planning_sessions, db_session):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(budget={**BUDGET, "mode": "total"}))
        record_payment(session, session.get(Trip, job.trip_id), 40000)
    result, _ = send(client, {"requirement_changes": [req("budget", {"amount_minor": 80000, "mode": "remaining", "currency": "CNY"},
                "还可花八百", part_quotes={"mode": "还可花"})]}, text="酒店已付，之后还可花八百", trip=job.trip_id)
    assert not result["rejected"] and not result["proposals"]
    with planning_sessions.begin() as session:
        trip = session.get(Trip, job.trip_id)
        budget = current_document(session, trip)["budget"]["value"]
        assert budget["baseline_expense_revision"] == 1 and budget["mode"] == "remaining"
        record_payment(session, trip, 10000)
        latest = enqueue(session, [], trip_id=trip.trip_id)
    assert worker(planning_sessions).run_once(job_id=latest.job_id)
    response = client.get(f"/api/v2/trips/{job.trip_id}/budget-summary", headers=OWNER)
    assert response.status_code == 200 and response.json()["remaining_minor"] == 70000
    assert db_session.scalar(select(func.count()).select_from(ExpenseRecord)) == 2


@pytest.mark.parametrize("message,clarification", [
    ("我晚到了，多待半小时", "请确认活动、当前位置和实际到达时间，以及本次调整范围。"),
    ("第三天十点出发", "请通过重排入口选择第三天，保留其他日期和固定安排。"),
    ("今天和明天都少走路", "请明确两天内的步行上限和允许调整的日期，再从重排入口核对。"),
])
def test_spoken_replan_scope_can_clarify_without_unsafe_global_replan(client, s6_candidate, db_session, message, clarification):
    candidate = s6_candidate
    version = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    before = client.get(f"/api/v2/trips/{candidate.trip_id}", headers=OWNER).json()
    result, _ = send(client, {"intents": [{"kind": "feedback"}],
                             "clarifications": [{"about": "replan_scope", "text": clarification}]},
                     trip=candidate.trip_id, text=message)
    assert result["stop_reason"] == "final" and clarification in result["display_text"]
    assert not result["applied"] and result["itinerary_version_id"] == version
    assert client.get(f"/api/v2/trips/{candidate.trip_id}", headers=OWNER).json() == before
    assert db_session.scalar(select(func.count()).select_from(PlanningJob)) == 1


def test_workflow_no_new_evidence_stops_with_specific_queries_and_no_writes(client, s6_candidate, db_session):
    trip_id = s6_candidate.trip_id
    before = client.get(f"/api/v2/trips/{trip_id}", headers=OWNER).json()
    result, model = send(client, trip=trip_id, text="查找三个未知地点", script=[
        ModelReply(tool_calls=[ToolCall("catalog_search", {"q": query})])
        for query in ("no-such-place-one", "no-such-place-two", "no-such-place-three")])
    # 第四次是不带工具的收尾调用；脚本用完（收尾失败）时退回无进展的说明。
    assert result["stop_reason"] == "no_progress" and len(model.calls) == 4 and model.calls[-1]["tools"] == []
    assert not result["applied"] and len(result["answer"]["queries"]) == 3
    assert all(query["data"]["items"] == [] for query in result["answer"]["queries"])
    assert result["answer"]["unfinished"] and "没有查到更多信息" in result["display_text"]
    assert client.get(f"/api/v2/trips/{trip_id}", headers=OWNER).json() == before


@pytest.mark.parametrize("message", ["可以", "不接受任何调整，先放着", "回来了，继续查看"])
def test_conflict_completion_and_model_agreement_wait_for_real_accept_event(client, planning_sessions, db_session, message):
    job, report, proposals = conflict(planning_sessions)
    before = client.get(f"/api/v2/trips/{job.trip_id}", headers=OWNER).json()
    result, _ = send(client, {"intents": [{"kind": "feedback"}],
                             "answer": {"text": "已确认取舍并保存正式路线", "basis": "none"}},
                     trip=job.trip_id, text=message)
    assert result["stage"] == "conflict" and result["job"]["status"] == "succeeded"
    assert result["job"]["business_result"] == "proven_conflict"
    assert result["candidate"] is None and result["itinerary_version_id"] is None
    assert "已确认取舍并保存正式路线" not in result["display_text"]
    assert not result["applied"] and result["proposals"]
    assert all(row["kind"] == "proposal" for row in result["confirmation_buttons"])
    assert client.get(f"/api/v2/trips/{job.trip_id}", headers=OWNER).json() == before


def test_known_food_focus_does_not_repeat_card_or_change_must_priorities(client, planning_sessions, db_session):
    job = enqueue(db_session, [("place:park", "must"), ("vendor:vendor1", "must")], document(play_eat_focus="eat"))
    db_session.commit()
    result, _ = send(client, {"questions": [{"fields": ["play_eat_focus"], "card": {"title": "玩还是吃？"},
                                           "reason": "两组有取舍"}]}, trip=job.trip_id, text="我已经说过美食为主")
    assert not any("play_eat_focus" in question["fields"] for question in result["questions"])
    trip = db_session.get(Trip, job.trip_id)
    assert current_document(db_session, trip)["play_eat_focus"]["value"] == "eat"
    assert all(row["priority"] == "must" for row in db_session.get(InterestSnapshot, trip.current_interest_snapshot_id).entries)


def test_spoken_meal_authorization_needs_explicit_snack_substitution(client, planning_sessions, db_session, planning_catalog):
    from bianliang.content.models import PriceRule
    from bianliang.planning.models import CandidatePlan

    for vendor in ("vendor1", "vendor2"):
        planning_catalog.add(PriceRule, price_rule_id=f"price:{vendor}", object_type="vendor", object_id=vendor,
                             amount_minor=1000, currency="CNY", unit="person")
    job = enqueue(db_session, [("food:cake", "must")])
    db_session.commit()
    for phrase, authorization, expected_count in (("收藏的糖糕之外再安排午餐", lunch(), 2),
            ("用糖糕代替午餐", lunch(substitute="food:cake"), 1)):
        result, _ = send(client, {"requirement_changes": [req("meal_authorizations", authorization, phrase)],
                                 "planning_request": True}, trip=job.trip_id, text=phrase)
        assert not result["rejected"] and result["job"]["is_current_input"]
        job_id = UUID(result["job"]["job_id"])
        assert worker(planning_sessions).run_once(job_id=job_id)
        candidate = db_session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job_id))
        assert candidate.status == "confirmable" and len(candidate.day["activities"]) == expected_count
        food_costs = [row for row in candidate.costs["items"] if row["category"] == "food"]
        assert len(food_costs) == len({row["activity_id"] for row in food_costs}) == expected_count
        assert sum(row["amount_minor"] for row in food_costs) == 2000 * expected_count
        assert client.get(f"/api/v2/trips/{job.trip_id}", headers=OWNER).json()["current_itinerary_version_id"] is None


@pytest.mark.parametrize("business,stage", [("feasible", "candidate"), ("need_facts", "collect"), ("proven_conflict", "conflict")])
def test_background_completion_during_query_resumes_latest_outcome_and_omits_answered_card(
        client, planning_sessions, db_session, planning_catalog, business, stage):
    from bianliang.planning.transfers import UnavailableTransferProvider
    from bianliang.requirements.service import ask_question

    doc = document()
    if business == "proven_conflict":
        doc = document(day_windows={"default": {"start": "09:00", "end": "17:00"}, "overrides": {}},
                       visit_durations={"place:park": {"minutes": 540}})
    old = enqueue(db_session, [("place:park", "must")], doc)
    question = ask_question(db_session, old.trip_id, ["spiciness"], {"title": "口味？"})
    db_session.commit()
    response = client.post(f"/api/v2/questions/{question.question_id}/answers", headers=OWNER,
                           json={"expected_revision": 1, "answers": [{"field": "spiciness", "state": "value", "value": {"max": "none"}}]})
    assert response.status_code == 200, response.text
    with planning_sessions.begin() as session:
        job = enqueue(session, [], trip_id=old.trip_id)

    def finish(messages, tools):
        kwargs = {"provider": UnavailableTransferProvider()} if business == "need_facts" else {}
        assert worker(planning_sessions, **kwargs).run_once(job_id=job.job_id)
        return {"intents": [{"kind": "question"}], "answer": {"text": "当日节目资料见查询。", "evidence": [0]}}

    result, _ = send(client, trip=job.trip_id, text="节目当天有什么场次？", script=[
        ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "program:show1", "date": "2026-11-17"})]), finish])
    assert result["stage"] == stage and result["job"]["status"] == "succeeded"
    assert result["job"]["business_result"] == business
    assert str(question.question_id) not in result["resume"]["pending_question_ids"]
    assert not result["applied"]
    if business == "feasible":
        assert result["candidate"]["confirmable"]
    elif business == "need_facts":
        assert result["candidate"] is None and result["job"]["result_ref"]["gaps"]
    else:
        assert result["candidate"] is None and result["proposals"]
