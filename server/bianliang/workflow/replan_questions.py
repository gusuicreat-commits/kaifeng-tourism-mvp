from datetime import date, timedelta
from uuid import UUID

from bianliang.assistant.contract import ReplanRequest
from bianliang.itinerary.models import ItineraryVersion
from bianliang.requirements import schemas, service as requirements
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.workflow.replanning import apply_replan
from bianliang.workflow.state import version_refs


def pending_replan_answer(session, trip, conversation_id, result):
    if result.replan_request or not conversation_id or not result.requirement_changes:
        return None
    questions = requirements.list_questions(session, trip.trip_id)
    for question in reversed(questions):
        if (question.conversation_ref != conversation_id
                or question.card.get("purpose") not in ("replan_location", "replan_dates")):
            continue
        matches = [index for index, change in enumerate(result.requirement_changes) if change.field == question.fields[0]]
        if len(matches) == 1:
            return question, matches[0]
    return None


def validate_replan_answer(session, trip, question, body):
    if body.expected_revision != trip.requirement_revision or question.card["expected_versions"] != version_refs(trip):
        raise RequirementError(409, "replan_question_stale")
    field = question.fields[0]
    if (len(body.answers) != 1 or not isinstance(body.answers[0], dict)
            or body.answers[0].get("field") != field or body.answers[0].get("state") != "value"):
        raise RequirementError(422, "invalid_replan_answer")
    document = requirements.current_document(session, trip)
    raw = {**body.answers[0], "provenance": {"channel": "text", "quote": "replan question answer"}}
    try:
        _, adopted = requirements.preview_change(session, trip, raw, document)
    except InvalidChange as error:
        raise RequirementError(422, error.reason) from error
    return adopted["value"]


def resume_replan_question(session, trip, question, owner, answer, *, turn_id=None, now=None,
                           requirements_before=None, interests_before=None):
    field = question.fields[0]
    request = ReplanRequest.model_validate(question.card["replan_request"])
    if field == "dates":
        start, end = (date.fromisoformat(answer[key]) for key in ("start_date", "end_date"))
        request = request.model_copy(update={"dates": [str(start + timedelta(days=index)) for index in range((end - start).days + 1)], "day_refs": []})
    base = session.get(ItineraryVersion, trip.current_itinerary_version_id)
    context = {"formal": base.content}
    applied, rejected = [], []
    question.status, question.answered_revision = "answered", trip.requirement_revision
    apply_replan(session, trip, owner, question.conversation_ref, turn_id or UUID(question.card["source_turn_id"]),
                 question.card["source_text"], request, context, [], applied, rejected,
                 location_override=answer if field == "start_point" else None, now=now,
                 requirements_before=requirements_before, interests_before=interests_before)
    if rejected:
        raise RequirementError(422, "invalid_replan_answer", rejected=rejected)
    session.flush()
    return applied


def answer_replan_question(session, trip, question, owner, body):
    answer = validate_replan_answer(session, trip, question, body)
    applied = resume_replan_question(session, trip, question, owner, answer)
    document = requirements.current_document(session, trip)
    return schemas.PatchResult(revision=trip.requirement_revision, fields=document, applied=applied, rejected=[],
                               needs_recheck=requirements.needs_recheck(document), missing_key_requirements=requirements.missing_fields(document))
