from copy import deepcopy
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.content.models import CatalogItem, Place
from bianliang.planning.meals import explicit_meals
from bianliang.requirements import pending_periods, schemas
from bianliang.requirements.defaults import DEFAULT_VALUES
from bianliang.requirements.errors import InvalidChange, RequirementError
from bianliang.requirements.fields import FIELD_REGISTRY, budget_categories
from bianliang.requirements.models import Question, RequirementRevision
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import Trip
from bianliang.workspace.service import get_trip

VALUE_REASONS = {
    "invalid_date_range", "window_crosses_midnight", "coordinates_need_pair", "party_breakdown_mismatch",
    "party_students_exceed",
    "rest_windows_not_allowed", "substitution_needs_meal", "unsupported_currency",
}


def empty_document() -> dict[str, Any]:
    return {field: schemas.FieldValue().model_dump() for field in FIELD_REGISTRY}


def current_revision(session: Session, trip: Trip) -> RequirementRevision | None:
    if trip.requirement_revision:
        return session.scalar(select(RequirementRevision).where(
            RequirementRevision.trip_id == trip.trip_id, RequirementRevision.revision_no == trip.requirement_revision,
        ))
    return None


def revision_document(revision: RequirementRevision | None) -> dict[str, Any]:
    document = empty_document()
    if revision is not None:
        document.update(deepcopy({name: value for name, value in revision.document.items()
                                  if name != pending_periods.DOCUMENT_KEY}))
    return document


def current_document(session: Session, trip: Trip) -> dict[str, Any]:
    return revision_document(current_revision(session, trip))


def pending_free_periods(revision: RequirementRevision | None) -> dict:
    return revision.document.get(pending_periods.DOCUMENT_KEY, {}).get("pending", {}) if revision else {}


def dates_value(document: dict[str, Any]) -> dict[str, str] | None:
    field = document["dates"]
    return field["value"] if field["state"] == "value" else None


def outside_dates(days, dates: dict[str, str] | None) -> bool:
    return any(dates is None or not dates["start_date"] <= str(day) <= dates["end_date"] for day in days)


def needs_recheck(document: dict[str, Any]) -> list[schemas.Recheck]:
    dates = dates_value(document)
    result = []
    for name in ("day_windows", "meal_authorizations"):
        field = document[name]
        if field["state"] != "value":
            continue
        if name == "day_windows":
            days = field["value"]["overrides"]
        else:
            meals = explicit_meals(field)
            days = [entry["date"] for entry in meals["meals"] + meals["snack_substitutions"]]
        if outside_dates(days, dates) or (name == "meal_authorizations" and dates is None):
            result.append(schemas.Recheck(field=name))
    preferences = document["session_preferences"]
    if dates and preferences["state"] == "value":
        days = [entry["date"] for entry in preferences["value"].values() if entry["date"] is not None]
        if outside_dates(days, dates):
            result.append(schemas.Recheck(field="session_preferences"))
    return result


def located(point: dict[str, Any] | None) -> bool:
    return bool(point and (point.get("place_id") or (point.get("lat") is not None and point.get("lon") is not None)))


def unlocated_endpoints(document: dict[str, Any]) -> list[str]:
    """Start and end points named in chat but not yet picked on the map cannot be planned from."""
    return [name for name in ("start_point", "end_point")
            if document[name]["state"] == "value" and not located(document[name]["value"])]


def missing_fields(document: dict[str, Any]) -> list[str]:
    stale = {entry.field for entry in needs_recheck(document)} | set(unlocated_endpoints(document))
    return [name for name, spec in FIELD_REGISTRY.items()
            if (spec.key and (document[name]["state"] == "unset" or name in stale))
            or (name == "meal_authorizations" and name in stale)]


def list_questions(session: Session, trip_id: UUID, status: str | None = "open") -> list[Question]:
    statement = select(Question).where(Question.trip_id == trip_id)
    if status is not None:
        statement = statement.where(Question.status == status)
    return list(session.scalars(statement.order_by(Question.created_at, Question.question_id)))


def question_view(question: Question) -> schemas.QuestionView:
    view = schemas.QuestionView.model_validate(question)
    if view.status == "open" and view.card.get("purpose") == "requirement_gap":
        view.fields = [field for field in view.fields if field not in DEFAULT_VALUES]
    return view


def question_views(session: Session, trip_id: UUID, status: str | None = "open") -> list[schemas.QuestionView]:
    return [view for question in list_questions(session, trip_id, status) if (view := question_view(question)).fields]


def requirement_summary(session: Session, trip: Trip) -> schemas.RequirementSummary:
    return schemas.RequirementSummary(
        revision=trip.requirement_revision, missing_key_requirements=missing_fields(current_document(session, trip)),
        open_questions=question_views(session, trip.trip_id),
    )


def requirements_view(session: Session, trip: Trip) -> schemas.RequirementsView:
    revision = current_revision(session, trip)
    document = revision_document(revision)
    return schemas.RequirementsView(
        **requirement_summary(session, trip).model_dump(), fields=document, needs_recheck=needs_recheck(document),
        pending_free_periods=pending_periods.pending_views(pending_free_periods(revision)),
    )


def get_revision(session: Session, trip: Trip, revision_no: int) -> RequirementRevision:
    revision = session.scalar(select(RequirementRevision).where(
        RequirementRevision.trip_id == trip.trip_id, RequirementRevision.revision_no == revision_no,
    ))
    if revision is None:
        raise RequirementError(404, "revision_not_found")
    return revision


def _parse_change(raw: Any, question: Question | None, proposal_id: UUID | None = None, *, arrange_card=False) -> schemas.FieldChange:
    if not isinstance(raw, dict):
        raise InvalidChange("invalid_change")
    field = raw.get("field")
    if not isinstance(field, str) or field not in FIELD_REGISTRY:
        raise InvalidChange("unknown_field")
    if question is not None:
        if field not in question.fields:
            raise InvalidChange("field_not_in_question")
        if "provenance" in raw:
            raise InvalidChange("invalid_provenance")
        raw = {**raw, "provenance": {"channel": "card", "question_id": str(question.question_id)}}
    try:
        change = schemas.FieldChange.model_validate(raw)
    except ValidationError as error:
        location = error.errors()[0]["loc"][0]
        reasons = {"state": "invalid_state", "strength": "invalid_strength", "provenance": "invalid_provenance"}
        raise InvalidChange(reasons.get(location, "invalid_change")) from error
    if (question is not None and "walking_limit_quote" in question.card
            and change.field == "walking_limit" and change.state == "value"):
        change.strength = "soft"
    if question is None and proposal_id is None and change.provenance.channel == "card" and not arrange_card:
        raise InvalidChange("card_channel_reserved")
    if question is None and change.provenance.question_id is not None:
        raise InvalidChange("invalid_provenance")
    if change.provenance.proposal_id != proposal_id:
        raise InvalidChange("invalid_provenance")
    return change


def _validate_dependencies(session: Session, name: str, value: Any, document: dict[str, Any]) -> None:
    dates = dates_value(document)
    if name == "free_days" and outside_dates(value, dates):
        raise InvalidChange("outside_dates")
    if name == "day_assignments":
        if outside_dates(value.values(), dates):
            raise InvalidChange("outside_dates")
        if any(session.get(CatalogItem, identity) is None for identity in value):
            raise InvalidChange("unknown_item")
    if name in ("start_point", "end_point") and value["place_id"] is not None:
        if session.get(Place, value["place_id"]) is None:
            raise InvalidChange("unknown_place")
    if name == "day_windows" and value["overrides"]:
        if dates is None:
            raise InvalidChange("overrides_need_dates")
        if outside_dates(value["overrides"], dates):
            raise InvalidChange("outside_dates")
    if name == "meal_authorizations":
        if dates is None:
            raise InvalidChange("needs_dates")
        meals = explicit_meals({"state": "value", "value": value})
        entries = meals["meals"] + meals["snack_substitutions"]
        if outside_dates([entry["date"] for entry in entries], dates):
            raise InvalidChange("outside_dates")
        for substitution in meals["snack_substitutions"]:
            item = session.get(CatalogItem, substitution["item_id"])
            if item is None or item.item_type not in ("food", "vendor"):
                raise InvalidChange("invalid_snack_item")
    if name == "session_preferences":
        for item_id, preference in value.items():
            item = session.get(CatalogItem, item_id)
            if item is None or item.item_type != "program":
                raise InvalidChange("invalid_program_item")
            if dates and preference["date"] is not None and outside_dates([preference["date"]], dates):
                raise InvalidChange("outside_dates")


def _field_value(session: Session, trip: Trip, change: schemas.FieldChange, document: dict[str, Any]) -> dict[str, Any]:
    spec = FIELD_REGISTRY[change.field]
    value, strength = None, change.strength
    if change.state == "unlimited" and not spec.allow_unlimited:
        raise InvalidChange("unlimited_not_allowed")
    if change.state != "value":
        if change.value is not None:
            raise InvalidChange("value_must_be_null")
        if strength is not None:
            raise InvalidChange("invalid_strength")
    else:
        if change.value is None:
            raise InvalidChange("value_required")
        if (spec.strength == "none" and strength is not None) or (spec.strength == "soft" and strength == "hard"):
            raise InvalidChange("invalid_strength")
        if spec.strength == "soft":
            strength = "soft"
        try:
            value = spec.value_model.model_validate(change.value).model_dump(mode="json")
        except ValidationError as error:
            reason = next((entry["type"] for entry in error.errors() if entry["type"] in VALUE_REASONS), "invalid_value")
            raise InvalidChange(reason) from error
        _validate_dependencies(session, change.field, value, document)
        if change.field == "budget" and value["mode"] == "remaining":
            previous = document["budget"]
            old_value = previous["value"] if previous["state"] == "value" else None
            comparable = {key: item for key, item in value.items() if key != "baseline_expense_revision"}
            old_comparable = {key: item for key, item in (old_value or {}).items() if key != "baseline_expense_revision"}
            comparable["categories"] = budget_categories(comparable.get("categories"))
            old_comparable["categories"] = budget_categories(old_comparable.get("categories"))
            value["baseline_expense_revision"] = old_value["baseline_expense_revision"] if comparable == old_comparable else trip.expense_revision
    return {
        "state": change.state, "value": value, "strength": strength,
        "provenance": change.provenance.model_dump(mode="json", exclude_none=True),
        "updated_revision": trip.requirement_revision + 1,
    }


def _last_changes(changes: list[Any]) -> list[tuple[int, Any]]:
    last = {raw["field"]: index for index, raw in enumerate(changes) if isinstance(raw, dict) and isinstance(raw.get("field"), str)}
    return [(index, raw) for index, raw in enumerate(changes)
            if not isinstance(raw, dict) or not isinstance(raw.get("field"), str) or last[raw["field"]] == index]


def preview_change(session: Session, trip: Trip, raw: Any, document: dict[str, Any], *, arrange_card=False):
    change = _parse_change(raw, None, arrange_card=arrange_card)
    return change, _field_value(session, trip, change, document)


def _supersede_questions(session: Session, trip: Trip, document: dict[str, Any], answering: Question | None) -> None:
    missing = set(missing_fields(document))
    for question in list_questions(session, trip.trip_id):
        if answering is not None and question.question_id == answering.question_id:
            continue
        if question.card.get("purpose") == "requirement_gap":
            resolved = missing.isdisjoint(question.fields)
        else:
            resolved = all(document[name]["state"] != "unset" and document[name]["updated_revision"] > question.asked_at_revision
                           for name in question.fields)
        if resolved:
            question.status = "superseded"
            question.superseded_by_revision = trip.requirement_revision


def _refuse_side_effects(document: dict[str, Any], before: dict[str, Any], pending: dict[str, Any]) -> None:
    """自动保存可能存下填到一半的内容，会顺带删改别的条件的保存一律退回，等游客点保存。"""
    manual = []
    new_dates = dates_value(document)
    if document["dates"] != before["dates"] and new_dates is not None:
        assignments, free_days = before["day_assignments"], before["free_days"]
        if (pending  # 记下的待生效时段会按新日期落地或作废
                or (assignments["state"] == "value" and outside_dates(list(assignments["value"].values()), new_dates))
                or (free_days["state"] == "value" and outside_dates(free_days["value"], new_dates))):
            manual.append("dates")
    # 剩余预算每次改动都会把记账起点挪到现在。
    if document["budget"] != before["budget"] and any(
            budget["state"] == "value" and budget["value"]["mode"] == "remaining"
            for budget in (document["budget"], before["budget"])):
        manual.append("budget")
    if manual:
        raise RequirementError(409, "needs_manual_save", fields=manual)


def apply_changes(
    session: Session, trip: Trip, expected_revision: int, changes: list[Any], *, question: Question | None = None,
    proposal_id: UUID | None = None,
    proposal_ids: frozenset[UUID] = frozenset(),
    defer_adjustment=False, now=None, arrange_card=False, arrange_card_id=None,
    defer_free_periods=None, remove_pending_free_periods=(), autosave=False,
) -> schemas.PatchResult:
    if expected_revision != trip.requirement_revision:
        raise WorkspaceError(409, "revision_conflict", current_revision=trip.requirement_revision)
    revision = current_revision(session, trip)
    document = revision_document(revision)
    before = document.copy()
    previous_pending = pending_free_periods(revision)
    pending = {**previous_pending, **(defer_free_periods or {})}
    for day in remove_pending_free_periods:
        pending.pop(str(day), None)
    applied, rejected, changed, conflicts, adjusted = [], [], False, [], []
    ordered = sorted(_last_changes(changes), key=lambda entry: not (isinstance(entry[1], dict) and entry[1].get("field") == "dates"))
    for index, raw in ordered:
        try:
            approved_id = proposal_id
            raw_id = raw.get("provenance", {}).get("proposal_id") if isinstance(raw, dict) and isinstance(raw.get("provenance"), dict) else None
            if isinstance(raw_id, str) and any(str(identity) == raw_id for identity in proposal_ids):
                approved_id = UUID(raw_id)
            change = _parse_change(raw, question, approved_id, arrange_card=arrange_card)
            adopted = _field_value(session, trip, change, document)
            previous = document[change.field]
            if all(previous[key] == adopted[key] for key in ("state", "value", "strength")):
                adopted["updated_revision"] = previous["updated_revision"]
            elif change.base_revision is not None and change.base_revision != previous["updated_revision"]:
                conflicts.append(change.field)
            else:
                document[change.field] = adopted
                changed = True
            applied.append((index, {"field": change.field, **adopted}))
        except InvalidChange as error:
            rejected.append({"index": index, "field": raw.get("field") if isinstance(raw, dict) else None,
                             "reason": error.reason, "change": raw})
    if conflicts:
        # 整份条件的版本号对得上也不够：页面拿着旧内容改这一项时，别处已经改过它。
        raise RequirementError(409, "field_changed_elsewhere", fields=conflicts, current_revision=trip.requirement_revision)
    if autosave:
        _refuse_side_effects(document, before, pending)
    applied = [entry for _, entry in sorted(applied)]
    rejected.sort(key=lambda entry: entry["index"])
    # 清空日期时留着分日安排，等日期补齐再核对。
    if (any(row["field"] == "dates" for row in applied) and document["day_assignments"]["state"] == "value"
            and dates_value(document) is not None):
        # 改了日期后，落在新日期外的分日安排作废；素材和优先级不动，生成时重新安排到哪天。
        new_dates = dates_value(document)
        kept = {item: day for item, day in document["day_assignments"]["value"].items() if not outside_dates([day], new_dates)}
        if kept != document["day_assignments"]["value"]:
            document["day_assignments"] = {**document["day_assignments"], "value": kept,
                                           "updated_revision": trip.requirement_revision + 1}
            if any(row["field"] == "day_assignments" for row in applied):
                adjusted.append("day_assignments")
            applied = [row for row in applied if row["field"] != "day_assignments"]
            applied.append({"field": "day_assignments", **document["day_assignments"]})
            changed = True
    if not applied and (rejected or not (defer_free_periods or remove_pending_free_periods)):
        raise RequirementError(422, "no_valid_changes", rejected=rejected)
    notices = []
    if pending and any(row["field"] == "dates" and row["state"] == "value" for row in applied):
        direct_windows = next((row for row in applied if row["field"] == "day_windows"), None)
        overridden_days = ((direct_windows["value"] or {}).get("overrides", {}) if direct_windows else {})
        windows, adopted_periods, notices = pending_periods.resolve(document, pending, overridden_days)
        pending = {}
        if adopted_periods:
            adopted = {"state": "value", "value": windows, "strength": None,
                       "provenance": direct_windows["provenance"] if direct_windows else adopted_periods[-1]["provenance"],
                       "updated_revision": trip.requirement_revision + 1}
            document["day_windows"] = adopted
            if direct_windows is None:
                applied.append({"field": "day_windows", **adopted})
            else:
                direct_windows.update(adopted)
                adjusted.append("day_windows")
            changed = True
    saved = changed or pending != previous_pending
    if saved:
        metadata = {"pending": pending}
        if arrange_card_id and notices:
            metadata.update(arrange_card_id=arrange_card_id, notices=notices)
        session.add(RequirementRevision(
            trip_id=trip.trip_id, revision_no=trip.requirement_revision + 1, base_revision_no=trip.requirement_revision,
            document={**document, **({pending_periods.DOCUMENT_KEY: metadata} if pending or "notices" in metadata else {})},
            changes=applied, rejected=rejected,
        ))
        trip.requirement_revision += 1
        _supersede_questions(session, trip, document, question)
    if question is not None:
        if question.card.get("purpose") == "requirement_gap":
            resolved = set(missing_fields(document)).isdisjoint(question.fields)
        else:
            resolved = all(document[name]["state"] != "unset" for name in question.fields)
        if resolved:
            question.status, question.answered_revision = "answered", trip.requirement_revision
    session.flush()
    adjustment = None
    if changed:
        from bianliang.planning.input_adjustments import queue_adjustment

        adjustment = queue_adjustment(session, trip, requirements_before=before, now=now, defer=defer_adjustment)
    return schemas.PatchResult(
        revision=trip.requirement_revision, applied=applied, rejected=rejected, fields=document,
        needs_recheck=needs_recheck(document), missing_key_requirements=missing_fields(document),
        adjustment=adjustment, pending_free_periods=pending_periods.pending_views(pending), free_period_notices=notices,
        adjusted_fields=adjusted,
    )


def patch_requirements(session: Session, trip_id: UUID, owner_ref: str, body: schemas.PatchRequirements) -> schemas.PatchResult:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    if body.autosave and trip.current_itinerary_version_id is not None:
        raise RequirementError(409, "itinerary_already_confirmed")
    return apply_changes(session, trip, body.expected_revision, body.changes,
                         remove_pending_free_periods=body.remove_pending_free_periods, autosave=body.autosave)


def ask_question(session: Session, trip_id: UUID, fields: list[str], card: dict[str, Any], *, reask=False) -> Question | schemas.AlreadyAnswered:
    trip = session.scalar(select(Trip).where(Trip.trip_id == trip_id).with_for_update().execution_options(populate_existing=True))
    if trip is None:
        raise WorkspaceError(404, "trip_not_found")
    if not fields or any(name not in FIELD_REGISTRY for name in fields):
        raise RequirementError(422, "unknown_field")
    document = current_document(session, trip)
    unanswered = [name for name in dict.fromkeys(fields) if reask or document[name]["state"] == "unset"]
    if not unanswered:
        return schemas.AlreadyAnswered(fields=list(dict.fromkeys(fields)))
    for question in list_questions(session, trip_id):
        if card.get("purpose") == "requirement_gap" and question.card.get("purpose") in ("replan_location", "replan_dates"):
            continue
        if set(question.fields) == set(unanswered):
            return question
    question = Question(trip_id=trip_id, fields=unanswered, card=deepcopy(card), asked_at_revision=trip.requirement_revision)
    session.add(question)
    session.flush()
    return question


def answer_question(session: Session, question_id: UUID, owner_ref: str, body: schemas.AnswerQuestion) -> schemas.AnswerResult:
    from bianliang.workflow.gaps import BEFORE_DEPARTURE, REPLAN_QUESTION_PURPOSES, continue_after_answer
    from bianliang.workflow.models import Conversation

    question = session.scalar(select(Question).join(Trip).where(Question.question_id == question_id, Trip.owner_ref == owner_ref))
    if question is None:
        raise RequirementError(404, "question_not_found")
    conversation = None
    if question.conversation_ref is not None:
        conversation = session.scalar(select(Conversation).where(
            Conversation.conversation_id == question.conversation_ref,
            Conversation.trip_id == question.trip_id, Conversation.owner_ref == owner_ref,
        ).with_for_update())
    trip = get_trip(session, question.trip_id, owner_ref, lock=True)
    session.refresh(question)
    if question.status != "open":
        raise RequirementError(409, "question_not_open", status=question.status)
    if question.card.get("purpose") in REPLAN_QUESTION_PURPOSES:
        from bianliang.workflow.replan_questions import answer_replan_question

        patch = answer_replan_question(session, trip, question, owner_ref, body)
        return schemas.AnswerResult(**patch.model_dump())
    patch = apply_changes(session, trip, body.expected_revision, body.answers, question=question)
    result = schemas.AnswerResult(**patch.model_dump())
    if result.adjustment and result.adjustment.get("text"):
        from bianliang.workflow.models import Message

        result.next_step = schemas.NextStep(text=result.adjustment["text"])
        if conversation:
            message = Message(conversation_id=conversation.conversation_id, role="assistant", channel="card",
                              content=result.next_step.text, outcome_lines=[result.next_step.model_dump(exclude_none=True)])
            session.add(message)
            session.flush()
            result.follow_up_message_id = message.message_id
        return result
    if conversation and question.status == "answered" and trip.lifecycle in BEFORE_DEPARTURE:
        return continue_after_answer(session, trip, conversation, result, question=question, owner_ref=owner_ref)
    return result
