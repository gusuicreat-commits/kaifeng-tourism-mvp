from collections.abc import Sequence

from bianliang.requirements import schemas, service as requirements
from bianliang.requirements.defaults import DEFAULT_VALUES
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import needs_interest_confirmation
from bianliang.workflow.models import Message

GAP_GROUPS = (
    ("先定时间和人数", ("dates", "party")),
    ("从哪出发、到哪结束", ("start_point", "end_point")),
    ("吃饭和预算", ("meal_authorizations", "budget")),
)
BEFORE_DEPARTURE = ("draft", "confirmed")
REPLAN_QUESTION_PURPOSES = ("replan_location", "replan_dates")


def requests_planning(result):
    return result.planning_request or any(intent.kind == "planning_request" for intent in result.intents)


def next_gap_group(missing: Sequence[str]) -> tuple[str, list[str]] | None:
    for title, group in GAP_GROUPS:
        fields = [field for field in group if field in missing]
        if fields:
            return ("预算" if fields == ["budget"] else title), fields
    remaining = [field for field in missing if field not in DEFAULT_VALUES]
    return ("还有这些出行信息需要你填写", remaining) if remaining else None


def covering_question(questions, fields):
    return next((question for question in questions if question.status == "open"
                 and question.card.get("purpose") not in REPLAN_QUESTION_PURPOSES
                 and set(fields).issubset(question.fields)), None)


def ensure_gap_question(session, trip, conversation_id, missing):
    group = next_gap_group(missing)
    if group is None:
        return None, False
    title, fields = group
    question = covering_question(requirements.list_questions(session, trip.trip_id), fields)
    created = question is None
    if created:
        question = requirements.ask_question(session, trip.trip_id, fields,
                                             {"title": title, "purpose": "requirement_gap"}, reask=True)
    if question.conversation_ref is None:
        question.conversation_ref = conversation_id
    return question, created


def planning_next_step(*, missing=(), interests_confirmed=False):
    if missing:
        return schemas.NextStep(text=f"还差 {len(missing)} 项条件，先填下面这张卡")
    if not interests_confirmed:
        return schemas.NextStep(text="出行条件已填好，请确认你想玩和想吃的项目", action="confirm_interests")
    return schemas.NextStep(text="条件已经齐了，可以生成方案", action="generate_plan")


def continue_after_answer(session, trip, conversation, result):
    if result.missing_key_requirements:
        question, _ = ensure_gap_question(session, trip, conversation.conversation_id, result.missing_key_requirements)
        result.next_question = requirements.question_view(question)
        return result
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    interests_confirmed = not needs_interest_confirmation(trip, snapshot) and bool(snapshot.participating_groups)
    step = planning_next_step(interests_confirmed=interests_confirmed)
    message = Message(conversation_id=conversation.conversation_id, role="assistant", channel="card",
                      content=step.text, outcome_lines=[step.model_dump(exclude_none=True)])
    session.add(message)
    session.flush()
    result.next_step = step
    result.follow_up_message_id = message.message_id
    return result
