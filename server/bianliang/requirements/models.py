from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base


class RequirementRevision(Base):
    __tablename__ = "requirement_revisions"
    __table_args__ = (
        UniqueConstraint("trip_id", "revision_no", name="uq_requirement_revision"),
        CheckConstraint("revision_no >= 1 AND base_revision_no = revision_no - 1", name="ck_requirement_revision"),
    )

    revision_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    revision_no: Mapped[int] = mapped_column(Integer)
    base_revision_no: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict[str, Any]] = mapped_column(JSONB)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    rejected: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Question(Timestamps, Base):
    __tablename__ = "question_instances"
    __table_args__ = (
        Index("ix_question_instances_trip_status", "trip_id", "status"),
        CheckConstraint("cardinality(fields) > 0", name="ck_question_fields"),
        CheckConstraint("asked_at_revision >= 0", name="ck_question_asked_revision"),
        CheckConstraint("status IN ('open', 'answered', 'superseded', 'cancelled')", name="ck_question_status"),
        CheckConstraint(
            "(status = 'answered' AND answered_revision IS NOT NULL AND answered_revision >= asked_at_revision "
            "AND superseded_by_revision IS NULL) OR "
            "(status = 'superseded' AND superseded_by_revision IS NOT NULL AND superseded_by_revision > asked_at_revision "
            "AND answered_revision IS NULL) OR "
            "(status IN ('open', 'cancelled') AND answered_revision IS NULL AND superseded_by_revision IS NULL)",
            name="ck_question_resolution",
        ),
    )

    question_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    conversation_ref: Mapped[UUID | None] = mapped_column(ForeignKey("conversations.conversation_id", name="fk_question_conversation"), index=True)
    fields: Mapped[list[str]] = mapped_column(ARRAY(Text))
    card: Mapped[dict[str, Any]] = mapped_column(JSONB)
    asked_at_revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    answered_revision: Mapped[int | None] = mapped_column(Integer)
    superseded_by_revision: Mapped[int | None] = mapped_column(Integer)


# Workers also flush question mappers without importing the HTTP application.
from bianliang.workflow import models as workflow_models  # noqa: E402,F401
