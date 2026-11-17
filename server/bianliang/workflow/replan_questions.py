from datetime import date, timedelta
from uuid import UUID

from bianliang.assistant.contract import ReplanRequest
from bianliang.itinerary.models import ItineraryVersion
from bianliang.requirements import schemas, service as requirements
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.workflow.replanning import apply_replan
from bianliang.workflow.state import version_refs


def answer_replan_question(session, trip, question, owner, body):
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
    request = ReplanRequest.model_validate(question.card["replan_request"])
    if field == "dates":
        start, end = (date.fromisoformat(adopted["value"][key]) for key in ("start_date", "end_date"))
        request = request.model_copy(update={"dates": [str(start + timedelta(days=index)) for index in range((end - start).days + 1)], "day_refs": []})
    base = session.get(ItineraryVersion, trip.current_itinerary_version_id)
    context = {"formal": base.content}
    applied, rejected = [], []
    question.status, question.answered_revision = "answered", trip.requirement_revision
    apply_replan(session, trip, owner, question.conversation_ref, UUID(question.card["source_turn_id"]),
                 question.card["source_text"], request, context, [], applied, rejected,
                 location_override=adopted["value"] if field == "start_point" else None)
    if rejected:
        raise RequirementError(422, "invalid_replan_answer", rejected=rejected)
    session.flush()
    return schemas.PatchResult(revision=trip.requirement_revision, fields=document, applied=applied, rejected=[],
                               needs_recheck=requirements.needs_recheck(document), missing_key_requirements=requirements.missing_fields(document))
