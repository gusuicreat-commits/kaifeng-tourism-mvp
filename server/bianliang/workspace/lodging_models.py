from datetime import date, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, Text, Time, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base


class OvernightChoice(Timestamps, Base):
    __tablename__ = "overnight_choices"
    __table_args__ = (
        UniqueConstraint("trip_id", "night_date", name="uq_overnight_trip_night"),
        CheckConstraint("kind IN ('hotel_candidate', 'user_booked', 'custom_location')", name="ck_overnight_kind"),
        CheckConstraint("booked = (kind = 'user_booked')", name="ck_overnight_booked"),
        CheckConstraint("revision >= 1", name="ck_overnight_revision"),
    )

    choice_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    night_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(Text)
    place: Mapped[dict[str, Any]] = mapped_column(JSONB)
    provider_snapshot_id: Mapped[UUID | None] = mapped_column(ForeignKey("provider_snapshots.snapshot_id"), index=True)
    quote: Mapped[dict[str, Any]] = mapped_column(JSONB)
    booked: Mapped[bool] = mapped_column(Boolean)
    check_in_time: Mapped[time | None] = mapped_column(Time)
    check_out_time: Mapped[time | None] = mapped_column(Time)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer)


class TripCommitment(Base):
    __tablename__ = "trip_commitments"
    __table_args__ = (
        CheckConstraint("kind IN ('booked_session', 'held_ticket', 'booked_activity')", name="ck_commitment_kind"),
        CheckConstraint("revision >= 1", name="ck_commitment_revision"),
    )

    commitment_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    kind: Mapped[str] = mapped_column(Text)
    item_id: Mapped[str] = mapped_column(ForeignKey("catalog_items.item_id"), index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("show_sessions.session_id"), index=True)
    ticket_product_id: Mapped[str | None] = mapped_column(ForeignKey("ticket_products.ticket_product_id"), index=True)
    date: Mapped[date] = mapped_column(Date)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
