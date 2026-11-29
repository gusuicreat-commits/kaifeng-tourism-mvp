from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base


class TravelerNote(Base):
    __tablename__ = "traveler_notes"
    __table_args__ = (
        CheckConstraint("char_length(btrim(text)) > 0 AND char_length(text) <= 40", name="ck_traveler_note_text"),
        CheckConstraint("(source = 'manual' AND quote IS NULL AND source_message_id IS NULL) OR "
                        "(source = 'chat' AND quote IS NOT NULL AND char_length(quote) BETWEEN 1 AND 120 "
                        "AND source_message_id IS NOT NULL)", name="ck_traveler_note_source"),
    )

    note_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    quote: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    source_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.message_id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class Trip(Timestamps, Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("lifecycle IN ('draft', 'confirmed', 'in_progress', 'finished')", name="ck_trip_lifecycle"),
        CheckConstraint("basket_revision >= 0", name="ck_trip_basket_revision"),
        CheckConstraint("requirement_revision >= 0 AND expense_revision >= 0", name="ck_trip_input_revisions"),
        CheckConstraint("progress_version >= 0", name="ck_trip_progress_version"),
        CheckConstraint("lodging_revision >= 0", name="ck_trips_lodging_revision"),
        CheckConstraint("coverage_revision >= 0", name="ck_trips_coverage_revision"),
    )

    trip_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_ref: Mapped[str] = mapped_column(Text, index=True)
    city: Mapped[str] = mapped_column(Text, default="kaifeng", server_default="kaifeng")
    lifecycle: Mapped[str] = mapped_column(Text, default="draft", server_default="draft")
    basket_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    requirement_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    expense_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lodging_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    coverage_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    progress_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    replan_scope: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    lifecycle_start_key: Mapped[str | None] = mapped_column(Text)
    lifecycle_finish_key: Mapped[str | None] = mapped_column(Text)
    current_interest_snapshot_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("interest_snapshots.snapshot_id", name="fk_trips_current_interest_snapshot", use_alter=True),
        index=True,
    )
    current_itinerary_version_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("itinerary_versions.itinerary_version_id", name="fk_trips_current_itinerary", use_alter=True), index=True,
    )


class BasketItem(Timestamps, Base):
    __tablename__ = "basket_items"
    __table_args__ = (
        CheckConstraint("source IN ('user', 'assistant_recommended')", name="ck_basket_source"),
        CheckConstraint("interest_group IN ('play', 'eat')", name="ck_basket_interest_group"),
        CheckConstraint("priority IN ('must', 'want', 'backup')", name="ck_basket_priority"),
        CheckConstraint("rank IS NULL OR rank >= 1", name="ck_basket_rank"),
        CheckConstraint("added_revision >= 1 AND updated_revision >= added_revision", name="ck_basket_revisions"),
        CheckConstraint(
            "(removed_at IS NULL AND removed_revision IS NULL) OR "
            "(removed_at IS NOT NULL AND removed_revision IS NOT NULL AND removed_revision >= updated_revision)",
            name="ck_basket_removal",
        ),
        Index("uq_basket_active_item", "trip_id", "item_id", unique=True, postgresql_where=text("removed_at IS NULL")),
    )

    basket_item_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    source: Mapped[str] = mapped_column(Text, default="user", server_default="user")
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    item_id: Mapped[str] = mapped_column(ForeignKey("catalog_items.item_id"), index=True)
    interest_group: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(Text)
    rank: Mapped[int | None] = mapped_column(Integer)
    expression: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    note: Mapped[str | None] = mapped_column(Text)
    added_revision: Mapped[int] = mapped_column(Integer)
    updated_revision: Mapped[int] = mapped_column(Integer)
    removed_revision: Mapped[int | None] = mapped_column(Integer)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InterestSnapshot(Base):
    __tablename__ = "interest_snapshots"
    __table_args__ = (
        Index("uq_interest_snapshot_revision", "trip_id", "basket_revision", unique=True,
              postgresql_where=text("NOT is_partial")),
        CheckConstraint("basket_revision >= 0", name="ck_snapshot_basket_revision"),
    )

    snapshot_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    basket_revision: Mapped[int] = mapped_column(Integer)
    is_partial: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    entries: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    participating_groups: Mapped[list[str]] = mapped_column(ARRAY(Text))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FactGap(Timestamps, Base):
    __tablename__ = "fact_gaps"
    __table_args__ = (
        CheckConstraint("requirement IN ('blocking', 'advisory')", name="ck_fact_gap_requirement"),
        CheckConstraint("status IN ('open', 'resolved', 'not_applicable')", name="ck_fact_gap_status"),
        Index("ix_fact_gaps_trip_status", "trip_id", "status"),
    )

    gap_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    job_ref: Mapped[str | None] = mapped_column(Text)
    input_ref: Mapped[str | None] = mapped_column(Text)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    target_date: Mapped[date | None] = mapped_column(Date)
    field: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    requirement: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
