from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, Uuid, Integer, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base

OBJECT_TYPES = (
    "place", "program", "show_session", "opening_rule", "regular_opening_rule", "regular_show_session", "food", "vendor", "food_supply",
    "price_rule", "ticket_product", "ticket_coverage", "program_ticket_inclusion", "place_entrance", "catalog_item", "source", "fact_evidence",
)


class ContentChangeSet(Timestamps, Base):
    __tablename__ = "content_change_sets"
    __table_args__ = (CheckConstraint("status IN ('draft', 'validated', 'published', 'rejected')", name="ck_change_set_status"),)

    change_set_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="draft", server_default="draft")
    created_by: Mapped[str] = mapped_column(Text)
    source_note: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContentChange(Base):
    __tablename__ = "content_changes"
    __table_args__ = (
        CheckConstraint("object_type IN (" + ", ".join(repr(kind) for kind in OBJECT_TYPES) + ")", name="ck_content_change_type"),
        CheckConstraint("operation IN ('create', 'update', 'withdraw')", name="ck_content_change_operation"),
    )

    change_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    change_set_id: Mapped[UUID] = mapped_column(ForeignKey("content_change_sets.change_set_id"), index=True)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    base_revision: Mapped[int | None] = mapped_column(Integer)
    validation: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
