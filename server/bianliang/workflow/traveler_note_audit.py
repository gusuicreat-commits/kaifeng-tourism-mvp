from copy import deepcopy
from uuid import UUID

from sqlalchemy import select

from bianliang.workflow.models import AgentTurn, Message
from bianliang.workspace.traveler_notes import NOTE_EFFECTS, NOTE_FIELDS


def note_input_present(context, outcome):
    return bool(context["traveler_notes"] or any(outcome.raw_result.get(field) for field in NOTE_FIELDS))


def recent_note_input(session, messages):
    turns = {row.turn_id for row in messages if row.turn_id is not None}
    return bool(turns and session.scalar(select(AgentTurn.turn_id).where(
        AgentTurn.turn_id.in_(turns), AgentTurn.context_digest.has_key("traveler_note_input")).limit(1)))


def private_result(result):
    answer = result.answer
    return {"intents": [{"kind": row.kind} for row in result.intents],
            "interest_changes": [{"action": row.action} for row in result.interest_changes],
            "answer": {"basis": answer.basis, "evidence": answer.evidence} if answer else None}


def archive_receipt(applied):
    applied = deepcopy(applied)
    response = applied["response"]
    visible = response.pop("visible_answer")
    applied["message_receipt"] = {"answer_length": len(visible) if visible is not None else None}
    response.pop("display_text")
    response.pop("outcome_lines")
    if response["answer"] is not None:
        response["answer"].pop("text")
    for row in applied["effects"]:
        if row["kind"] in NOTE_EFFECTS:
            row.pop("note_text", None)
    return applied


def restore_receipt(response, applied, message):
    length = applied["message_receipt"]["answer_length"]
    visible = message.content[:length] if length is not None else None
    response.update(visible_answer=visible, display_text=message.content, outcome_lines=message.outcome_lines)
    if response["answer"] is not None:
        response["answer"]["text"] = visible
    texts = {(row["kind"], row["note_id"]): row["note_text"] for row in message.outcome_lines if row["kind"] in NOTE_EFFECTS}
    for row in response["applied"]:
        if row["kind"] in NOTE_EFFECTS:
            row["note_text"] = texts[row["kind"], row["note_id"]]
    return response


def replay_receipt(session, applied):
    response = deepcopy(applied["response"])
    if "message_receipt" in applied:
        message = session.scalar(select(Message).where(Message.turn_id == UUID(response["turn_id"]),
                                                       Message.role == "assistant"))
        return restore_receipt(response, applied, message)
    return response
