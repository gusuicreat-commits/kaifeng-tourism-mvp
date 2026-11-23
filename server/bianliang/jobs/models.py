from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.content.models import Timestamps
from bianliang.db import Base


class PlanningInputSnapshot(Base):
    __tablename__ = "planning_input_snapshots"
    __table_args__ = (
        CheckConstraint("requirement_revision_no >= 0 AND expense_revision >= 0", name="ck_planning_input_revisions"),
        CheckConstraint("jsonb_typeof(fact_snapshot) = 'object'", name="ck_planning_fact_snapshot"),
        CheckConstraint("lodging_revision >= 0", name="ck_planning_input_snapshots_lodging_revision"),
        CheckConstraint("coverage_revision >= 0", name="ck_planning_input_snapshots_coverage_revision"),
    )

    input_snapshot_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    interest_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("interest_snapshots.snapshot_id"), index=True)
    requirement_revision_no: Mapped[int] = mapped_column(Integer)
    requirement_document: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expense_revision: Mapped[int] = mapped_column(Integer)
    lodging_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    coverage_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lodging_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    base_itinerary_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    progress_version: Mapped[int | None] = mapped_column(Integer)
    fact_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    replan_scope: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanningJob(Timestamps, Base):
    __tablename__ = "planning_jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('initial', 'alternative', 'replan', 'resume_after_facts', 'trial')", name="ck_planning_job_kind"),
        CheckConstraint(
            "status IN ('queued', 'preparing', 'solving', 'reviewing', 'succeeded', 'failed', 'cancelled', 'invalidated')",
            name="ck_planning_job_status",
        ),
        CheckConstraint(
            "business_result IS NULL OR (status = 'succeeded' AND business_result IN "
            "('need_user_info', 'need_facts', 'proven_conflict', 'not_found_yet', 'feasible'))",
            name="ck_planning_job_business_result",
        ),
        CheckConstraint("result_ref IS NULL OR status = 'succeeded'", name="ck_planning_job_result_ref"),
        CheckConstraint("attempt >= 0 AND max_attempts >= 1", name="ck_planning_job_attempts"),
        Index("uq_planning_jobs_idempotency", "trip_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
        Index("ix_planning_jobs_status_lease", "status", "lease_expires_at"),
    )

    job_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    input_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("planning_input_snapshots.input_snapshot_id"), index=True)
    kind: Mapped[str] = mapped_column(Text)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    objective: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    business_result: Mapped[str | None] = mapped_column(Text)
    result_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidated_reason: Mapped[str | None] = mapped_column(Text)
    retry_of_job_id: Mapped[UUID | None] = mapped_column(ForeignKey("planning_jobs.job_id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobEvent(Base):
    __tablename__ = "job_events"

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("planning_jobs.job_id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
