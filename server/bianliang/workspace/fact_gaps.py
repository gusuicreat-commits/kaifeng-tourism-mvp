from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import FactGap


def record_gap(
    session: Session,
    trip_id: UUID,
    *,
    object_type: str,
    object_id: str,
    field: str,
    reason: str,
    requirement: Literal["blocking", "advisory"],
    job_ref: str | None = None,
    input_ref: str | None = None,
    target_date: date | None = None,
) -> FactGap:
    gap = FactGap(
        trip_id=trip_id, object_type=object_type, object_id=object_id, field=field, reason=reason,
        requirement=requirement, job_ref=job_ref, input_ref=input_ref, target_date=target_date,
    )
    session.add(gap)
    session.flush()
    return gap


def resolve_gap(
    session: Session,
    trip_id: UUID,
    gap_id: UUID,
    *,
    status: Literal["resolved", "not_applicable"] = "resolved",
    resolution: dict[str, Any] | None = None,
) -> FactGap:
    if status not in ("resolved", "not_applicable"):
        raise ValueError("invalid_gap_resolution_status")
    gap = session.scalar(select(FactGap).where(FactGap.trip_id == trip_id, FactGap.gap_id == gap_id).with_for_update())
    if gap is None:
        raise WorkspaceError(404, "fact_gap_not_found")
    gap.status = status
    gap.resolution = resolution
    session.flush()
    return gap


def list_open_gaps(session: Session, trip_id: UUID) -> list[FactGap]:
    return list(session.scalars(select(FactGap).where(
        FactGap.trip_id == trip_id, FactGap.status == "open",
    ).order_by(FactGap.created_at, FactGap.gap_id)))
