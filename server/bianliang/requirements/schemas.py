from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_serializer

from bianliang.calendar_types import CalendarDate
from bianliang.requirements.defaults import DEFAULT_VALUES
from bianliang.requirements.pending_periods import DOCUMENT_KEY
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
    # 改这一项时依据的版本（该项的 updated_revision）；这一项在别处改过就拒收，免得用旧内容盖掉。
    base_revision: Revision | None = None


class PatchRequirements(RequestBody):
    expected_revision: Revision
    changes: list[Any]
    remove_pending_free_periods: list[CalendarDate] = []
    # 自动保存：只在还没有正式行程时写入，且不做会顺带删改别的内容的保存（见 apply_changes）。
    autosave: bool = False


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


class PendingFreePeriod(BaseModel):
    date: CalendarDate
    label: str
    # 日期定下后这天要用的时段（如“晚上自己安排”就到 18:00 结束）。
    window: dict[str, str]


class RequirementsView(RequirementSummary):
    fields: dict[str, FieldValue]
    needs_recheck: list[Recheck]
    default_values: dict[str, Any] = DEFAULT_VALUES
    pending_free_periods: list[PendingFreePeriod] = []


class PatchResult(BaseModel):
    revision: int
    applied: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    needs_recheck: list[Recheck]
    fields: dict[str, FieldValue]
    missing_key_requirements: list[str]
    default_values: dict[str, Any] = DEFAULT_VALUES
    adjustment: dict[str, Any] | None = None
    pending_free_periods: list[PendingFreePeriod] = []
    free_period_notices: list[str] = []
    # 这次请求里发来、但后端存下时又改了内容的项（如把记下的待生效时段合进每天时间）。
    adjusted_fields: list[str] = []


class NextStep(BaseModel):
    kind: Literal["next_step"] = "next_step"
    text: str
    action: Literal["confirm_interests", "generate_plan"] | None = None
    job_id: UUID | None = None

    @model_serializer(mode="wrap")
    def _omit_missing_job(self, handler):
        data = handler(self)
        if data.get("job_id") is None:
            data.pop("job_id", None)
        return data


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

    @field_validator("document", mode="before")
    @classmethod
    def omit_pending_metadata(cls, document):
        return {name: value for name, value in document.items() if name != DOCUMENT_KEY}
