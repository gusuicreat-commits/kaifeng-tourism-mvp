from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.requirements.models import Question
from bianliang.requirements.service import ask_question
from bianliang.workflow.gaps import next_gap_group
from bianliang.workflow.models import AgentTurn
from bianliang.workspace.models import Trip
from tests.assistant_helpers import send
from tests.s3_helpers import change, patch, requirements
from tests.test_assistant_workflow import trip_with_interests
from tests.test_requirements import VALUES
from tests.test_workspace import OWNER

TIME = ("先定时间和人数", ["dates", "party"])
TRANSPORT = ("从哪出发、到哪结束", ["start_point", "end_point"])
MEALS = ("吃饭和预算", ["meal_authorizations", "budget"])
BUDGET = ("预算", ["budget"])
ALL_FIELDS = TIME[1] + TRANSPORT[1] + BUDGET[1]


@pytest.mark.parametrize("missing, expected", [
    (ALL_FIELDS, TIME),
    (MEALS[1], MEALS),
    (["budget", "party", "day_windows"], (TIME[0], ["party"])),
    (["budget", "transport_modes", "start_point"], (TRANSPORT[0], ["start_point"])),
    (["day_windows", "transport_modes"], None),
    (["budget", "future_field"], BUDGET),
    (["future_field"], ("还有这些出行信息需要你填写", ["future_field"])),
    ([], None),
])
def test_next_gap_group_order_and_fallback(missing, expected):
    assert next_gap_group(missing) == expected


def answer(client, question_id, revision, fields, *, values=VALUES):
    response = client.post(f"/api/v2/questions/{question_id}/answers", headers=OWNER, json={
        "expected_revision": revision,
        "answers": [{"field": field, "state": "value", "value": values[field]} for field in fields],
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("confirmed", [False, True])
def test_answered_conversation_cards_continue_without_model_and_restore_next_step(client, db_session, planning_catalog, confirmed):
    trip = trip_with_interests(db_session) if confirmed else None
    result, model = send(client, {"intents": [{"kind": "planning_request"}]}, text="帮我安排",
                         trip=trip.trip_id if trip else None)
    calls = len(model.calls)
    assert result["job"] is None
    assert {row["kind"] for row in result["outcome_lines"]} == {"question", "next_step"}
    codes = [reason["code"] for reason in result["rejected"][0]["reasons"]]
    assert codes == (["missing_key_requirements"] if confirmed else ["interests_not_confirmed", "missing_key_requirements"])
    conversation = result["conversation_id"]
    question, = result["questions"]
    revision = 0
    for title, fields in (TIME, TRANSPORT, BUDGET):
        assert question["card"]["title"] == title
        assert question["fields"] == fields and question["conversation_ref"] == conversation
        assert requirements(client, result)["open_questions"] == [question]
        receipt = answer(client, question["question_id"], revision, fields)
        assert not receipt["rejected"]
        revision, question = receipt["revision"], receipt["next_question"]
    assert question is None and receipt["missing_key_requirements"] == []
    assert receipt["next_step"] == ({"kind": "next_step", "text": "条件已经齐了，可以生成方案", "action": "generate_plan"}
        if confirmed else {"kind": "next_step", "text": "出行条件已填好，请确认你想玩和想吃的项目", "action": "confirm_interests"})
    assert len(model.calls) == calls
    assert requirements(client, result)["open_questions"] == []
    history = client.get(f"/api/v2/assistant/conversations/{conversation}", headers=OWNER).json()
    assert len(history["messages"]) == 3
    message = history["messages"][-1]
    assert message["message_id"] == receipt["follow_up_message_id"]
    assert message["outcome_lines"] == [receipt["next_step"]] and message["visible_answer"] is None
    planned, _ = send(client, {"planning_request": True}, text="生成方案", conversation=conversation)
    if confirmed:
        assert planned["job"]["status"] == "queued"
    else:
        assert planned["job"] is None
        assert planned["outcome_lines"] == [receipt["next_step"]]


def test_model_key_question_is_replaced_but_feedback_card_is_kept(client, db_session):
    result, _ = send(client, {"intents": [{"kind": "feedback"}], "questions": [
        {"fields": ["dates", "party"], "card": {"title": "模型挑选的条件"}, "reason": "缺条件"},
        {"fields": ["day_windows", "transport_modes"], "card": {"title": "有默认值的条件"}, "reason": "缺条件"},
        {"fields": ["pace"], "card": {"title": "想怎么调整？", "options": ["减少站点"]}, "reason": "方向不清"},
    ]}, text="帮我调整一下")
    assert {row["card"]["title"]: row["fields"] for row in result["questions"]} == {"想怎么调整？": ["pace"], TIME[0]: TIME[1]}
    turn = db_session.get(AgentTurn, UUID(result["turn_id"]))
    assert set(turn.context_digest["missing_key_requirements"]) == set(ALL_FIELDS)
    assert turn.context_digest["next_gap_group"] == TIME[1]


def test_existing_covering_card_is_reused_and_partial_answer_does_not_advance(client, db_session, s3_trip):
    trip_id = UUID(s3_trip["trip_id"])
    existing = ask_question(db_session, trip_id, [*TIME[1], "pace"], {"title": "已有的卡片"})
    db_session.commit()
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip_id)
    assert [row["question_id"] for row in result["questions"]] == [str(existing.question_id)]
    assert result["questions"][0]["conversation_ref"] == result["conversation_id"]
    assert db_session.scalar(select(func.count()).select_from(Question)) == 1
    assert not any(row["kind"] == "not_applied" for row in result["outcome_lines"])

    other = patch(client, s3_trip, [change(field, VALUES[field]) for field in TIME[1] + ["pace"]])
    assert requirements(client, s3_trip)["open_questions"] == []
    result, _ = send(client, {"planning_request": True}, text="继续规划", conversation=result["conversation_id"])
    question, = result["questions"]
    receipt = answer(client, question["question_id"], other["revision"], ["start_point"])
    assert receipt["next_question"] is None and receipt["next_step"] is None
    assert requirements(client, s3_trip)["open_questions"][0]["question_id"] == question["question_id"]


def test_condition_page_and_non_conversation_card_do_not_start_followups(client, db_session, s3_trip):
    patch(client, s3_trip, [change("party", VALUES["party"])])
    assert requirements(client, s3_trip)["open_questions"] == []
    existing = ask_question(db_session, UUID(s3_trip["trip_id"]), ["dates"], {"title": "日期"})
    db_session.commit()
    result = answer(client, existing.question_id, 1, ["dates"])
    assert result["next_question"] is None and result["next_step"] is None
    assert requirements(client, s3_trip)["open_questions"] == []


def test_in_progress_conversation_card_does_not_resume_predeparture_questions(client, db_session, s3_trip):
    trip_id = UUID(s3_trip["trip_id"])
    request = {"questions": [{"fields": ["pace"], "card": {"title": "节奏"}, "reason": "方向不清"}]}
    result, _ = send(client, request, text="太累", trip=trip_id)
    db_session.get(Trip, trip_id).lifecycle = "in_progress"
    db_session.commit()
    existing, = result["questions"]
    result = answer(client, existing["question_id"], 0, ["pace"])
    assert result["next_question"] is None and result["next_step"] is None
    assert requirements(client, s3_trip)["open_questions"] == []


def test_stale_meals_are_asked_and_stale_day_windows_remain_flagged(client, s3_trip):
    patch(client, s3_trip, [change(field, VALUES[field]) for field in [*ALL_FIELDS, "day_windows", "meal_authorizations"]])
    new_dates = {"start_date": "2026-11-19", "end_date": "2026-11-19"}
    current = patch(client, s3_trip, [change("dates", new_dates)])
    assert current["missing_key_requirements"] == ["meal_authorizations"]
    assert {row["field"] for row in current["needs_recheck"]} == {"day_windows", "meal_authorizations"}
    result, _ = send(client, {"planning_request": True}, text="帮我安排", trip=s3_trip["trip_id"])
    first, = result["questions"]
    assert first["fields"] == ["meal_authorizations"]
    receipt = answer(client, first["question_id"], current["revision"], ["meal_authorizations"],
                     values={"meal_authorizations": {"meals": [], "snack_substitutions": []}})
    assert not receipt["rejected"] and receipt["next_question"] is None
    assert receipt["needs_recheck"] == [{"field": "day_windows", "reason": "outside_dates"}]


def test_open_legacy_gap_card_omits_defaulted_fields(client, db_session, s3_trip):
    trip_id = UUID(s3_trip["trip_id"])
    existing = ask_question(db_session, trip_id, ["dates", "day_windows", "party"],
                            {"title": TIME[0], "purpose": "requirement_gap"})
    ask_question(db_session, trip_id, ["transport_modes"], {"purpose": "requirement_gap"})
    db_session.commit()
    result, _ = send(client, {"planning_request": True}, text="开始规划", trip=trip_id)
    question, = result["questions"]
    assert question["question_id"] == str(existing.question_id) and question["fields"] == TIME[1]
    assert requirements(client, s3_trip)["open_questions"] == [question]
