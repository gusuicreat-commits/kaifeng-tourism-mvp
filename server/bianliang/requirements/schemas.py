from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from bianliang.requirements.defaults import DEFAULT_VALUES
from bianliang.workspace.schemas import RequestBody, Revision


class Provenance(RequestBody):
    channel: Literal["card", "text", "voice"]
    quote: str | None = None
    question_id: UUID | None = None
    proposal_id: UUID | None = None


class FieldChange(RequestBody):
    field: str
    state: Literal["unset", "unlimited", "value"]
    value: Any = None
    strength: Literal["hard", "soft"] | None = None
    provenance: Provenance


class PatchRequirements(RequestBody):
    expected_revision: Revision
    changes: list[Any]


class AnswerQuestion(RequestBody):
    expected_revision: Revision
    answers: list[Any]


class FieldValue(BaseModel):
    state: Literal["unset", "unlimited", "value"] = "unset"
    value: Any = None
    strength: Literal["hard", "soft"] | None = None
    provenance: dict[str, Any] | None = None
    updated_revision: int = 0


class Recheck(BaseModel):
    field: str
    reason: Literal["outside_dates"] = "outside_dates"


class QuestionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    question_id: UUID
    trip_id: UUID
    conversation_ref: UUID | None
    fields: list[str]
    card: dict[str, Any]
    asked_at_revision: int
    status: Literal["open", "answered", "superseded", "cancelled"]
    answered_revision: int | None
    superseded_by_revision: int | None
    created_at: datetime
    updated_at: datetime


class AlreadyAnswered(BaseModel):
    fields: list[str]


class RequirementSummary(BaseModel):
    revision: int
    missing_key_requirements: list[str]
    open_questions: list[QuestionView]


class RequirementsView(RequirementSummary):
    fields: dict[str, FieldValue]
    needs_recheck: list[Recheck]
    default_values: dict[str, Any] = DEFAULT_VALUES


class PatchResult(BaseModel):
    revision: int
    applied: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    needs_recheck: list[Recheck]
    fields: dict[str, FieldValue]
    missing_key_requirements: list[str]
    default_values: dict[str, Any] = DEFAULT_VALUES
    adjustment: dict[str, Any] | None = None


class NextStep(BaseModel):
    kind: Literal["next_step"] = "next_step"
    text: str
    action: Literal["confirm_interests", "generate_plan"] | None = None


class AnswerResult(PatchResult):
    next_question: QuestionView | None = None
    next_step: NextStep | None = None
    follow_up_message_id: UUID | None = None


class RevisionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    revision_id: UUID
    trip_id: UUID
    revision_no: int
    base_revision_no: int
    document: dict[str, FieldValue]
    changes: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    created_at: datetime
