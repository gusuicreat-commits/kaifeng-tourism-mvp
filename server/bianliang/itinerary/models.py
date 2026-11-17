from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class ItineraryVersion(Base):
    __tablename__ = "itinerary_versions"
    __table_args__ = (
        UniqueConstraint("trip_id", "version_no", name="uq_itinerary_trip_version"),
        CheckConstraint("version_no >= 1", name="ck_itinerary_version_no"),
    )

    itinerary_version_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    source_candidate_id: Mapped[UUID] = mapped_column(ForeignKey("candidate_plans.candidate_id"), index=True)
    input_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("planning_input_snapshots.input_snapshot_id"), index=True)
    previous_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("itinerary_versions.itinerary_version_id"), index=True)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fact_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    engine_version: Mapped[str] = mapped_column(Text)
    policy_version: Mapped[str] = mapped_column(Text)
    contract_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConfirmationReceipt(Base):
    __tablename__ = "confirmation_receipts"
    __table_args__ = (UniqueConstraint("trip_id", "idempotency_key", name="uq_confirmation_idempotency"),)

    receipt_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(Text)
    candidate_id: Mapped[UUID] = mapped_column(ForeignKey("candidate_plans.candidate_id"), index=True)
    itinerary_version_id: Mapped[UUID] = mapped_column(ForeignKey("itinerary_versions.itinerary_version_id"), index=True)
    request_fingerprint: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProgressEvent(Base):
    __tablename__ = "progress_events"
    __table_args__ = (
        UniqueConstraint("trip_id", "idempotency_key", name="uq_progress_idempotency"),
        CheckConstraint("kind IN ('arrived', 'started', 'completed', 'skipped', 'correction')", name="ck_progress_kind"),
        CheckConstraint(
            "(kind = 'correction' AND corrects_event_id IS NOT NULL AND corrected_kind IS NOT NULL "
            "AND corrected_kind IN ('arrived', 'started', 'completed', 'skipped', 'void')) OR "
            "(kind <> 'correction' AND corrects_event_id IS NULL AND corrected_kind IS NULL)",
            name="ck_progress_correction",
        ),
    )

    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    activity_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    corrects_event_id: Mapped[UUID | None] = mapped_column(ForeignKey("progress_events.event_id"), index=True)
    corrected_kind: Mapped[str | None] = mapped_column(Text)
    location: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    note: Mapped[str | None] = mapped_column(Text)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
