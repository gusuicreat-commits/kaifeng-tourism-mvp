from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from bianliang.jobs.schemas import IdempotencyKey
from bianliang.requirements.schemas import Provenance
from bianliang.workspace.schemas import RequestBody, Revision

class ConfirmItinerary(RequestBody):
    candidate_id: UUID
    idempotency_key: IdempotencyKey
    expected_base_itinerary_version_id: UUID | None
    expected_progress_version: Revision


class LifecycleWrite(RequestBody):
    action: Literal["start", "finish"]
    idempotency_key: IdempotencyKey


class ProgressWrite(RequestBody):
    activity_id: Annotated[str, Field(min_length=1)]
    kind: Literal["arrived", "started", "completed", "skipped", "correction"]
    occurred_at: AwareDatetime
    expected_progress_version: Revision
    idempotency_key: IdempotencyKey
    corrects_event_id: UUID | None = None
    corrected_kind: Literal["arrived", "started", "completed", "skipped", "void"] | None = None
    location: dict[str, Any] | None = None
    note: str | None = None
    provenance: Provenance

    @model_validator(mode="after")
    def correction_fields(self):
        if self.kind == "correction":
            if self.corrects_event_id is None or self.corrected_kind is None:
                raise ValueError("correction_requires_target_and_kind")
        elif self.corrects_event_id is not None or self.corrected_kind is not None:
            raise ValueError("only_correction_can_correct")
        return self


class RecordView(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ItineraryVersionView(RecordView):
    itinerary_version_id: UUID
    trip_id: UUID
    version_no: int
    source_candidate_id: UUID
    input_snapshot_id: UUID
    previous_version_id: UUID | None
    content: dict[str, Any]
    fact_refs: list[dict[str, Any]]
    engine_version: str
    policy_version: str
    contract_version: str
    created_at: datetime


class ReceiptView(RecordView):
    receipt_id: UUID
    trip_id: UUID
    idempotency_key: str
    candidate_id: UUID
    itinerary_version_id: UUID
    request_fingerprint: str
    created_at: datetime


class ConfirmationView(BaseModel):
    receipt: ReceiptView
    itinerary_version: ItineraryVersionView


class ProgressEventView(RecordView):
    event_id: UUID
    trip_id: UUID
    activity_id: str
    kind: str
    occurred_at: datetime
    corrects_event_id: UUID | None
    corrected_kind: str | None
    location: dict[str, Any] | None
    note: str | None
    provenance: dict[str, Any]
    idempotency_key: str
    recorded_at: datetime
