from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class VisitDurationCache(Base):
    __tablename__ = "visit_duration_cache"

    cache_key: Mapped[str] = mapped_column(Text, primary_key=True)
    estimate: Mapped[dict[str, Any]] = mapped_column(JSONB)


class CandidatePlan(Base):
    __tablename__ = "candidate_plans"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'confirmable', 'confirmed', 'invalidated', 'superseded')", name="ck_candidate_status"),
        CheckConstraint("solve_seconds >= 0", name="ck_candidate_solve_seconds"),
    )

    candidate_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("planning_jobs.job_id"), unique=True, index=True)
    input_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("planning_input_snapshots.input_snapshot_id"), index=True)
    status: Mapped[str] = mapped_column(Text)
    day: Mapped[dict[str, Any]] = mapped_column(JSONB)
    days: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    weather: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    interest_outcomes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB)
    meals: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    costs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    assumptions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    diff: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    engine_version: Mapped[str] = mapped_column(Text)
    policy_version: Mapped[str] = mapped_column(Text)
    contract_version: Mapped[str] = mapped_column(Text)
    stop_reason: Mapped[str] = mapped_column(Text)
    solve_seconds: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConflictReport(Base):
    __tablename__ = "conflict_reports"

    report_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("planning_jobs.job_id"), unique=True, index=True)
    input_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("planning_input_snapshots.input_snapshot_id"), index=True)
    involved: Mapped[dict[str, Any]] = mapped_column(JSONB)
    constraints: Mapped[list[str]] = mapped_column(JSONB)
    explanation_facts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    scope: Mapped[str] = mapped_column(Text)
    missing: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    completeness: Mapped[str] = mapped_column(Text)
    engine_version: Mapped[str] = mapped_column(Text)
    policy_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
