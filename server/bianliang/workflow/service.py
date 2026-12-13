from copy import deepcopy
from datetime import UTC, date, datetime
from functools import cache
from hashlib import sha256
import json
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, text, tuple_

from bianliang.assistant.agent import run_agent
from bianliang.accounts.quota import count_turn
from bianliang.assistant.client import redact_model_text
from bianliang.assistant.tools import ReadTools, tool_schemas
from bianliang.requirements.service import empty_document, missing_fields
from bianliang.workspace.service import create_trip, get_trip
from bianliang.workflow.apply import apply_result
from bianliang.workflow.basket_notes import active_notes, reminders_for
from bianliang.workflow.gaps import next_gap_group, requests_planning
from bianliang.workflow.grounding import grounded_items
from bianliang.workflow.models import AgentTurn, Conversation, Message, WorkflowRun
from bianliang.workflow.outcomes import basket_note_line, nothing_changed_line, outcome_lines, plain_answer_text, receipt_text, stopped_text
from bianliang.workflow.proposals import open_proposals
from bianliang.workflow.prevalidate import prevalidate_result
from bianliang.workflow.requirement_hints import requirement_hints
from bianliang.workflow.state import RECENT_MESSAGE_LIMIT, activity_summary, allowed_tools, local_today, read_state, version_refs
from bianliang.workflow.traveler_note_audit import (
    archive_receipt, note_input_present, private_result, recent_note_input, replay_receipt,
)
from bianliang.workflow.traveler_notes import note_input_error
from bianliang.workspace.traveler_notes import NOTE_EFFECTS


def get_conversation(session, identity, owner, *, lock=False):
    statement = select(Conversation).where(Conversation.conversation_id == identity, Conversation.owner_ref == owner)
    if lock:
        statement = statement.with_for_update()
    conversation = session.scalar(statement.execution_options(populate_existing=True))
    if conversation is None:
        raise HTTPException(404, "conversation_not_found")
    return conversation


def summarize(state):
    digest = deepcopy(state)
    digest.pop("trip", None)
    requirements = digest.get("requirements")
    missing = requirements["missing_key_requirements"] if requirements else missing_fields(empty_document())
    group = next_gap_group(missing)
    digest["missing_key_requirements"] = missing
    digest["next_gap_group"] = group[1] if group else []
    if digest.get("candidate"):
        row = digest["candidate"]
        digest["candidate"] = {key: row[key] for key in ("candidate_id", "status", "confirmable", "is_current_input", "coverage", "costs")}
        digest["candidate"]["activities"] = [activity for day in row.get("days") or [row["day"]]
                                               for activity in activity_summary(day)]
    if digest.get("job"):
        row = digest["job"]
        digest["job"] = {key: row[key] for key in ("job_id", "status", "business_result", "is_current_input", "result_ref")}
    return digest


def answer_for(session, outcome, rejected, *, changed=True):
    if outcome.stop_reason != "final":
        queries = [{"index": i, "tool": row["name"], "status": row["status"],
                    "data": row["result"]["data"], "gaps": row["result"]["gaps"]} for i, row in enumerate(outcome.tool_calls)]
        return {"text": stopped_text(session, outcome),
                "evidence": list(range(len(queries))), "queries": queries, "unfinished": ["回答与变更核对"]}
    answer = outcome.result.answer.model_dump() if outcome.result.answer else None
    if answer:
        invalid = [i for i in answer["evidence"] if type(i) is not int or not 0 <= i < len(outcome.tool_calls)]
        if invalid or (answer["basis"] == "tools" and not answer["evidence"]):
            rejected.append({"kind": "answer", "reason": "invalid_evidence"})
            answer = None
    intents = {intent.kind for intent in outcome.result.intents}
    # Change turns normally hide the model's own wording so receipts stay authoritative; when nothing changed,
    # a tool-backed explanation (e.g. "no show tomorrow, so no swap") is the only thing the user can read.
    allowed = (outcome.result.clarifications or "question" in intents or intents == {"smalltalk"}
               or (answer is not None and answer["basis"] == "tools" and not changed))
    return answer if allowed else None


def load_event(session, owner, body):
    # Initial retries arrive before the client has a conversation ID.
    key = f"assistant:{owner}:{body.conversation_id or 'new'}:{body.event_id}"
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
    if body.conversation_id:
        conversation = get_conversation(session, body.conversation_id, owner, lock=True)
        existing = session.scalar(select(Message).where(Message.conversation_id == conversation.conversation_id,
                                                        Message.event_id == body.event_id))
    else:
        existing = session.scalar(select(Message).join(Conversation).where(Conversation.owner_ref == owner,
                    Message.event_id == body.event_id).order_by(Message.created_at).limit(1))
        conversation = session.get(Conversation, existing.conversation_id) if existing else None
    return conversation, existing


def attach_conversation(session, owner, body, conversation):
    trip = get_trip(session, body.trip_id, owner) if body.trip_id else None
    if conversation is None:
        conversation = Conversation(owner_ref=owner, trip_id=body.trip_id)
        session.add(conversation)
        session.flush()
    elif trip:
        if conversation.trip_id is not None and conversation.trip_id != trip.trip_id:
            raise HTTPException(409, "conversation_trip_mismatch")
        conversation.trip_id = trip.trip_id
    if conversation.trip_id:
        trip = get_trip(session, conversation.trip_id, owner)
    message = Message(conversation_id=conversation.conversation_id, role="user", channel=body.channel,
                      content=body.text, event_id=body.event_id)
    session.add(message)
    session.flush()
    return conversation, message, trip


def recent_messages_for(session, message):
    recent = list(session.scalars(select(Message).where(
        Message.conversation_id == message.conversation_id,
        tuple_(Message.created_at, Message.message_id) < (message.created_at, message.message_id),
    ).order_by(Message.created_at.desc(), Message.message_id.desc()).limit(RECENT_MESSAGE_LIMIT)))
    return recent[::-1]


def removed_notes_in(recent_messages, active):
    """最近这些消息里记下或删掉过、现在已不在这趟行程里的同行情况（聊天里说“忘掉”或在页面上删除）。
    文字只取自这些消息本来就带着的回执，不另外保存；消息滑出最近窗口后自然不再出现。"""
    active_ids = {row["note_id"] for row in active or []}
    removed = {}
    for row in recent_messages:
        for line in getattr(row, "outcome_lines", None) or []:
            if (isinstance(line, dict) and line.get("kind") in NOTE_EFFECTS and line.get("note_text")
                    and line.get("note_id") not in active_ids):
                removed.setdefault(line["note_id"], line["note_text"])
    return list(removed.values())


def context_for(body, state, names, recent_messages):
    removed = removed_notes_in(recent_messages, state.get("traveler_notes"))
    return {**summarize(state), "page_context": body.page_context.model_dump() if body.page_context else None,
            "today": str(local_today()), "current_message": body.text,
            "recent_messages": [{"role": row.role, "content": row.content} for row in recent_messages],
            **({"removed_traveler_notes": removed} if removed else {}),
            "requirement_schema": requirement_hints(),
            "allowed_tools": names}


def confirmation_buttons(trip_id, latest, proposals):
    buttons = [{"kind": "proposal", "proposal_id": row["proposal_id"],
                "endpoint": f"/api/v2/trips/{trip_id}/proposals/{row['proposal_id']}/confirm",
                "expected_versions": row["expected_versions"], "enabled": row["premise_status"] in ("not_needed", "satisfied")}
               for row in proposals]
    if latest["candidate"] and latest["candidate"]["confirmable"]:
        buttons.append({"kind": "candidate", "candidate_id": latest["candidate"]["candidate_id"],
                        "endpoint": f"/api/v2/trips/{trip_id}/itinerary/confirm",
                        "expected_base_itinerary_version_id": latest["versions"]["itinerary_version_id"],
                        "expected_progress_version": latest["versions"]["progress_version"]})
    return buttons


def message_response(session, conversation, message, turn_id, latest, proposals, outcome, applied, rejected):
    if any(row["kind"] == "arrange_card" for row in applied):
        latest = {**latest, "questions": [row for row in latest["questions"]
                                          if row["card"].get("purpose") != "requirement_gap"]}
    answer = answer_for(session, outcome, rejected, changed=bool(proposals or any(row["kind"] not in NOTE_EFFECTS for row in applied)))
    visible_answer = plain_answer_text(answer["text"]) if answer else None
    lines = outcome_lines(session, latest, applied, proposals, rejected, outcome.result.clarifications,
                          final=outcome.stop_reason == "final", intents=outcome.result.intents, text=message.content)
    if not visible_answer and not lines and not proposals and outcome.stop_reason == "final":
        lines.append(nothing_changed_line(outcome.result.intents))
    return jsonable_encoder({"conversation_id": conversation.conversation_id, "message_id": message.message_id,
        "trip_id": conversation.trip_id, "stage": latest["stage"], "answer": answer,
        "visible_answer": visible_answer, "outcome_lines": lines, "display_text": receipt_text(visible_answer, lines),
        "applied": applied, "rejected": rejected, "proposals": proposals, "questions": latest["questions"],
        "job": latest["job"], "candidate": latest["candidate"],
        "itinerary_version_id": latest["versions"].get("itinerary_version_id"),
        "resume": {"pending_question_ids": [row["question_id"] for row in latest["questions"]],
                   "latest_job_status": latest["job"]["status"] if latest["job"] else None},
        "confirmation_buttons": confirmation_buttons(conversation.trip_id, latest, proposals),
        "stop_reason": outcome.stop_reason, "turn_id": turn_id, "versions": latest["versions"]})


def append_basket_reminders(session, run_id, notes, message, outcome, response):
    reminders = reminders_for(session, run_id, notes, message.content, outcome, visible_answer_text(response))
    if reminders:
        lines = response["outcome_lines"]
        lines.extend(basket_note_line(row["title"], row["note"]) for row in reminders)
        response["display_text"] = receipt_text(visible_answer_text(response), lines)
    return [{key: row[key] for key in ("item_id", "note_digest", "reasons")} for row in reminders]


def waiting_refs(state, proposals):
    return {"question_ids": [row["question_id"] for row in state["questions"]],
            "proposal_ids": [row["proposal_id"] for row in proposals],
            "candidate_id": (state["candidate"] or {}).get("candidate_id"), "job_id": (state["job"] or {}).get("job_id")}


def compact(value):
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, list):
        return [compact(item) for item in value[:10]]
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items() if key not in ("description", "raw_text", "schedule_text")}
    return value


def audit_calls(calls):
    return [{**row, "result": compact(row["result"]),
             "result_digest": sha256(json.dumps(row["result"], sort_keys=True, default=str).encode()).hexdigest()}
            for row in calls]


def token_count(usage, key):
    count = usage.get(key)
    return count if type(count) is int and count >= 0 else None


def model_call_audit(calls, *, private=False):
    keys = ("index", "purpose", "start_ms", "started_at", "first_token_ms", "latency_ms", "status", "retry",
            "streaming", "http_status", "output_length", "output_preview")
    return [{**{key: ("" if private and key == "output_preview" else call[key]) for key in keys},
             **({"normalized": call["normalized"]} if "normalized" in call else {}),
             **({"validation_errors": call["validation_errors"]} if "validation_errors" in call else {}),
             "input_tokens": token_count(call["usage"], "prompt_tokens"),
             "output_tokens": token_count(call["usage"], "completion_tokens"),
             "model_name": redact_model_text(call["model_name"]), "request_id": redact_model_text(call["request_id"])}
            for call in calls]


def persist_turn(session, run, conversation, message, context, outcome, client, response, latest, reminders, recent_messages):
    run.trip_id, run.stage, run.versions = conversation.trip_id, latest["stage"], latest["versions"]
    run.waiting_for = waiting_refs(latest, response["proposals"])
    run.updated_at = conversation.updated_at = datetime.now(UTC)
    turn_id = response["turn_id"]
    digest = dict(context)
    digest.pop("traveler_notes", None)
    digest.pop("removed_traveler_notes", None)
    note_input = note_input_present(context, outcome)
    private = note_input or recent_note_input(session, recent_messages)
    if note_input:
        digest["traveler_note_input"] = True
    if private:
        for key in ("current_message", "recent_messages"):
            digest.pop(key, None)
    if "basket" in digest:
        digest["basket"] = [{key: value for key, value in item.items() if key != "note"} for item in digest["basket"]]
    applied = {"effects": response["applied"], "response": response}
    if reminders:
        applied["basket_note_reminders"] = reminders
    if private:
        applied = archive_receipt(applied)
    turn = AgentTurn(turn_id=UUID(turn_id), run_id=run.run_id, message_id=message.message_id, stage=context["stage"],
                     allowed_tools=context["allowed_tools"], context_digest=jsonable_encoder(digest),
                     tool_calls=audit_calls(outcome.audited_tool_calls),
                     result=private_result(outcome.result) if private else outcome.raw_result,
                     applied=applied, rejected=response["rejected"],
                     stop_reason=outcome.stop_reason, model_name=client.model_name, latency_ms=outcome.latency_ms,
                     model_calls=model_call_audit(outcome.model_calls, private=private),
                     usage={**outcome.usage, **({"corrections": outcome.corrections} if outcome.corrections else {})})
    session.add(turn)
    session.flush()
    message.turn_id = turn.turn_id
    session.add(Message(conversation_id=conversation.conversation_id, role="assistant", channel="text", turn_id=turn.turn_id,
                        content=response["display_text"], outcome_lines=response["outcome_lines"] if private else None))
    session.flush()


def prepare_application(session, owner, conversation, trip, state, outcome, text):
    if outcome.stop_reason != "final":
        return trip
    if trip is not None:
        trip = get_trip(session, trip.trip_id, owner, lock=True)
        if version_refs(trip) != state["versions"]:
            outcome.stop_reason = "version_changed"
    elif (outcome.result.interest_changes or outcome.result.requirement_changes or outcome.result.questions
          or requests_planning(outcome.result) or outcome.result.arrange_request
          or outcome.result.replan_request or outcome.result.coverage_exception
          or any(not note_input_error(note, text) for note in outcome.result.traveler_notes)):
        trip = create_trip(session, owner, "kaifeng")
        conversation.trip_id = trip.trip_id
    return trip


def previous_interest_timing_source(session, message):
    from bianliang.workflow.replanning import local_time

    previous = session.execute(
        select(Message, AgentTurn).outerjoin(AgentTurn, AgentTurn.message_id == Message.message_id)
        .where(Message.conversation_id == message.conversation_id, Message.role == "user",
               tuple_(Message.created_at, Message.message_id) < (message.created_at, message.message_id))
        .order_by(Message.created_at.desc(), Message.message_id.desc()).limit(1)
    ).first()
    if previous is None:
        return None
    user_message, turn = previous
    today = turn.context_digest.get("today") if turn is not None else None
    return user_message.content, date.fromisoformat(today) if today else local_time(user_message.created_at).date()


async def send_message(session, owner, body, client, *, budgets=None, provider_query=None, diagnostics=None, clock=None):
    conversation, existing = load_event(session, owner, body)
    if existing:
        turn = session.scalar(select(AgentTurn).where(AgentTurn.message_id == existing.message_id))
        response = replay_receipt(session, turn.applied)
        response.setdefault("visible_answer", visible_answer_text(response))
        return response
    conversation, message, trip = attach_conversation(session, owner, body, conversation)
    state = read_state(session, conversation.trip_id, owner, include_basket_notes=True, include_traveler_notes=True)
    names = allowed_tools(state["stage"])
    run = session.scalar(select(WorkflowRun).where(WorkflowRun.conversation_id == conversation.conversation_id))
    if run is None:
        run = WorkflowRun(conversation_id=conversation.conversation_id, trip_id=conversation.trip_id,
                          stage=state["stage"], waiting_for={}, versions=state["versions"])
        session.add(run)
        session.flush()
    recent_messages = recent_messages_for(session, message)
    context = context_for(body, state, names, recent_messages)
    if clock:
        from zoneinfo import ZoneInfo
        context["today"] = str(clock().astimezone(ZoneInfo("Asia/Shanghai")).date())
    tools = ReadTools(session, owner, conversation.trip_id, names, provider_query=provider_query)

    def versions():
        return version_refs(get_trip(session, conversation.trip_id, owner)) if conversation.trip_id else {}

    @cache
    def previous_timing_source():
        return previous_interest_timing_source(session, message)

    def previous_timing_for(result):
        if any(change.timing and change.timing.quote not in body.text for change in result.interest_changes):
            return previous_timing_source()
        return None

    count_turn(session, owner)
    outcome = await run_agent(client, context, tool_schemas(names), tools, versions,
        prevalidate=lambda candidate: prevalidate_result(
            session, trip, body.text, body.channel, candidate, context, conversation.conversation_id,
            recent_messages=recent_messages, previous_timing=previous_timing_for(candidate.result)),
        **(budgets or {}))
    turn_id = uuid4()
    trip = prepare_application(session, owner, conversation, trip, state, outcome, body.text)
    notes = active_notes(session, trip.trip_id if trip else None)
    if outcome.stop_reason == "final":
        applied, rejected = apply_result(session, trip, owner, conversation.conversation_id, turn_id,
                                         body.text, body.channel, outcome, grounded_items(context, outcome.tool_calls),
                                         context=context, now=clock() if clock else None,
                                         previous_timing=previous_timing_for(outcome.result),
                                         recent_messages=recent_messages, message_id=message.message_id)
    else:
        applied, rejected = [], list(outcome.rejected)
    latest = read_state(session, conversation.trip_id, owner)
    proposals = open_proposals(session, conversation.trip_id)
    response = message_response(session, conversation, message, turn_id, latest, proposals, outcome, applied, rejected)
    reminders = append_basket_reminders(session, run.run_id, notes, message, outcome, response)
    persist_turn(session, run, conversation, message, context, outcome, client, response, latest, reminders, recent_messages)
    if diagnostics is not None:
        diagnostics.update(stage=context["stage"], model_calls=outcome.model_calls, tool_calls=outcome.audited_tool_calls,
                           raw_final_output=outcome.raw_final_output, agent_result=outcome.result.model_dump(mode="json"),
                           basket_note_reminders=reminders)
    return response


def visible_answer_text(response):
    return response.get("visible_answer", (response.get("answer") or {}).get("text"))


def history_message(message, applied):
    result = {key: getattr(message, key) for key in ("message_id", "role", "channel", "content", "turn_id", "created_at")}
    if message.role == "assistant":
        if applied and "message_receipt" in applied:
            length = applied["message_receipt"]["answer_length"]
            return {**result, "visible_answer": message.content[:length] if length is not None else None,
                    "outcome_lines": message.outcome_lines}
        if message.outcome_lines is not None:
            return {**result, "visible_answer": None, "outcome_lines": message.outcome_lines}
        response = (applied or {}).get("response", {})
        result["visible_answer"] = visible_answer_text(response)
        if "outcome_lines" in response:
            result["outcome_lines"] = response["outcome_lines"]
    return result


def conversation_view(session, identity, owner):
    conversation = get_conversation(session, identity, owner)
    messages = session.execute(select(Message, AgentTurn.applied)
        .outerjoin(AgentTurn, Message.turn_id == AgentTurn.turn_id)
        .where(Message.conversation_id == identity).order_by(Message.created_at, Message.message_id)).all()
    run = session.scalar(select(WorkflowRun).where(WorkflowRun.conversation_id == identity))
    state = read_state(session, conversation.trip_id, owner)
    return jsonable_encoder({"conversation_id": identity, "trip_id": conversation.trip_id,
        "messages": [history_message(message, applied) for message, applied in messages],
        "run": {"run_id": run.run_id, "stage": state["stage"], "versions": state["versions"],
                "waiting_for": waiting_refs(state, open_proposals(session, conversation.trip_id))} if run else None})
