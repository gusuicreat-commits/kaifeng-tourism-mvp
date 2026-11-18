from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base
from bianliang.planning import models as planning_models  # noqa: F401


class Conversation(Timestamps, Base):
    __tablename__ = "conversations"

    conversation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_ref: Mapped[str] = mapped_column(Text, index=True)
    trip_id: Mapped[UUID | None] = mapped_column(ForeignKey("trips.trip_id"), index=True)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "event_id", name="uq_message_event"),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_message_role"),
        CheckConstraint("channel IN ('text', 'voice', 'card')", name="ck_message_channel"),
    )

    message_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.conversation_id"), index=True)
    role: Mapped[str] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    outcome_lines: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    event_id: Mapped[str | None] = mapped_column(Text)
    turn_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_turns.turn_id", use_alter=True, name="fk_message_turn"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.conversation_id"), unique=True)
    trip_id: Mapped[UUID | None] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    stage: Mapped[str] = mapped_column(Text)
    waiting_for: Mapped[dict[str, Any]] = mapped_column(JSONB)
    versions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AgentTurn(Base):
    __tablename__ = "agent_turns"

    turn_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("workflow_runs.run_id"), index=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey("messages.message_id"), unique=True)
    stage: Mapped[str] = mapped_column(Text)
    allowed_tools: Mapped[list[str]] = mapped_column(ARRAY(Text))
    context_digest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    applied: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rejected: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    stop_reason: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(Text)
    latency_ms: Mapped[int] = mapped_column(Integer)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB)
    model_calls: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChangeProposal(Timestamps, Base):
    __tablename__ = "change_proposals"
    __table_args__ = (
        CheckConstraint("kind IN ('add_interest', 'change_priority', 'adopt_backup', 'remove_interest', 'relax_requirement', 'conflict_adjustment', 'coverage_exception')", name="ck_proposal_kind"),
        CheckConstraint("validation_status IN ('unverified', 'direction_only', 'verified_feasible', 'still_conflict', 'needs_facts', 'needs_user_info', 'not_found_yet')", name="ck_proposal_validation"),
        CheckConstraint("premise_status IN ('not_needed', 'pending', 'satisfied', 'failed')", name="ck_proposal_premise"),
        CheckConstraint("status IN ('open', 'accepted', 'rejected', 'expired')", name="ck_proposal_status"),
        UniqueConstraint("trip_id", "idempotency_key", name="uq_proposal_key"),
        Index("ix_proposal_trip_status", "trip_id", "status"),
    )

    proposal_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    kind: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    group_id: Mapped[UUID | None] = mapped_column(Uuid, index=True)
    premise: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    premise_status: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="open", server_default="open")
    expected_versions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source_turn_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_turns.turn_id", deferrable=True, initially="DEFERRED"), index=True)
    conflict_report_id: Mapped[UUID | None] = mapped_column(ForeignKey("conflict_reports.report_id"), index=True)
    validation_status: Mapped[str] = mapped_column(Text, default="unverified", server_default="unverified")
    trial_job_id: Mapped[UUID | None] = mapped_column(ForeignKey("planning_jobs.job_id"), index=True)
    trial_candidate_id: Mapped[UUID | None] = mapped_column(ForeignKey("candidate_plans.candidate_id"), index=True)
    trial_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    receipt: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
