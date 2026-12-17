from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bianliang.workspace.schemas import RequestBody
from bianliang.planner.contract import StayExtension

JobKind = Literal["initial", "alternative", "replan", "resume_after_facts", "trial"]
JobStatus = Literal["queued", "preparing", "solving", "reviewing", "succeeded", "failed", "cancelled", "invalidated"]
BusinessResult = Literal["need_user_info", "need_facts", "proven_conflict", "not_found_yet", "feasible"]
IdempotencyKey = Annotated[str, Field(strict=True, min_length=1)]


class CreateJob(RequestBody):
    kind: Annotated[str, Field(strict=True)]
    idempotency_key: IdempotencyKey
    scope: dict[str, Any] = Field(default_factory=dict)
    objective: str | None = None
    resume_of_job_id: UUID | None = None
    stay_extensions: list[StayExtension] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def check_resume_reference(self):
        if (self.kind == "resume_after_facts") != (self.resume_of_job_id is not None):
            raise ValueError("resume_of_job_id is required only for resume_after_facts")
        if self.stay_extensions and self.kind not in ("replan", "alternative"):
            raise ValueError("stay_extensions_require_replan")
        return self


class RetryJob(RequestBody):
    idempotency_key: IdempotencyKey


class JobInputView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    input_snapshot_id: UUID
    interest_snapshot_id: UUID
    requirement_revision_no: int
    expense_revision: int
    lodging_revision: int
    coverage_revision: int
    base_itinerary_version_id: UUID | None
    progress_version: int | None
    replan_scope: dict[str, Any]


class JobEventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: int
    at: datetime
    from_status: JobStatus | None
    to_status: JobStatus
    detail: dict[str, Any]


class JobFailure(BaseModel):
    code: str
    message: str
    retryable: bool
    detail: str | None = Field(default=None, exclude_if=lambda value: value is None)


class RouteProgress(BaseModel):
    stage: Literal["routes"] = "routes"
    day_index: int
    day_count: int
    done: int
    total: int
    started_at: datetime
    for_lodging: bool = Field(default=False, exclude_if=lambda value: not value)


# 进度存在库里，回退到旧版时旧版也要读得出：只用 routes 和 solve 两种阶段，新信息加成可选字段
# （tests/test_route_progress.py 守着）。挑住宿时的 solve 不带开始时刻，正式排行程的 solve 带。
class SolveProgress(BaseModel):
    stage: Literal["solve"] = "solve"
    started_at: datetime | None = Field(default=None, exclude_if=lambda value: value is None)
    max_seconds: float | None = Field(default=None, exclude_if=lambda value: value is None)


class JobView(BaseModel):
    job_id: UUID
    trip_id: UUID
    kind: JobKind
    scope: dict[str, Any]
    status: JobStatus
    business_result: BusinessResult | None
    result_ref: dict[str, Any] | None
    error: JobFailure | None
    progress: RouteProgress | SolveProgress | None = None
    cancel_requested: bool
    invalidated_reason: str | None
    retry_of_job_id: UUID | None
    attempt: int
    input: JobInputView
    is_current_input: bool
    can_preview_adjustment: bool = Field(default=False, exclude_if=lambda value: not value)
    events: list[JobEventView]


class JobResponse(BaseModel):
    job: JobView
