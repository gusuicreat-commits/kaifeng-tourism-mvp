from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class CoverageException(Base):
    __tablename__ = "coverage_exceptions"
    __table_args__ = (
        CheckConstraint("\"group\" IN ('play', 'eat')", name="ck_coverage_exception_group"),
        CheckConstraint("status IN ('active', 'void')", name="ck_coverage_exception_status"),
        UniqueConstraint("trip_id", "idempotency_key", name="uq_coverage_exception_key"),
    )

    exception_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"), index=True)
    group: Mapped[str] = mapped_column(Text)
    interest_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("interest_snapshots.snapshot_id"), index=True)
    source_job_id: Mapped[UUID] = mapped_column(ForeignKey("planning_jobs.job_id"), index=True)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    idempotency_key: Mapped[str] = mapped_column(Text)
