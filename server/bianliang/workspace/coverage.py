from uuid import UUID
from typing import Literal

from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import select

from bianliang.content.models import CatalogItem
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.coverage_models import CoverageException
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.schemas import RequestBody
from bianliang.workspace.service import get_trip


class AcceptCoverageException(RequestBody):
    group: Literal["play", "eat"]
    interest_snapshot_id: UUID
    source_job_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=200)
    provenance: dict


def active_exceptions(session, trip):
    rows = session.scalars(select(CoverageException).where(
        CoverageException.trip_id == trip.trip_id, CoverageException.status == "active",
        CoverageException.interest_snapshot_id == trip.current_interest_snapshot_id,
    ).order_by(CoverageException.exception_id))
    return [{"exception_id": str(row.exception_id), "group": row.group,
             "interest_snapshot_id": str(row.interest_snapshot_id), "status": row.status} for row in rows]


def blocking_must_items(session, snapshot, group):
    return [{"item_id": row["item_id"], "title": item.title if (item := session.get(CatalogItem, row["item_id"])) else row["item_id"]}
            for row in snapshot.entries if row["interest_group"] == group and row["priority"] == "must"]


def exception_offer(session, snapshot, group):
    blockers = blocking_must_items(session, snapshot, group)
    return {"group": group, "allowed": not blockers, "blocking_must_items": blockers}


def source_offer(session, trip, group, source_job_id):
    job = session.get(PlanningJob, source_job_id)
    if job is None or job.trip_id != trip.trip_id:
        raise JobError(404, "job_not_found")
    source = session.get(PlanningInputSnapshot, job.input_snapshot_id)
    if source.interest_snapshot_id != trip.current_interest_snapshot_id:
        raise JobError(409, "interest_snapshot_changed")
    candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id, CandidatePlan.variant == "default"))
    coverage = (candidate.coverage if candidate else (job.result_ref or {}).get("coverage", {})).get(group, {})
    reported = coverage.get("participating") is True and coverage.get("covered_items") == []
    checks = candidate.review if candidate else (job.result_ref or {}).get("review", {})
    reported |= any(row.get("code") == "group_not_covered" and row.get("group", row.get("detail", {}).get("group")) == group
                    for row in checks.get("issues", []))
    if job.kind == "trial" or job.status != "succeeded" or not reported:
        raise JobError(422, "group_not_reported_uncovered")
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id)
    if group not in snapshot.participating_groups:
        raise JobError(422, "group_not_participating")
    return exception_offer(session, snapshot, group)


def exception_view(row):
    return jsonable_encoder({column.key: getattr(row, column.key) for column in row.__table__.columns})


def accept_exception(session, trip_id, owner, body):
    trip = get_trip(session, trip_id, owner, lock=True)
    existing = session.scalar(select(CoverageException).where(
        CoverageException.trip_id == trip_id, CoverageException.idempotency_key == body.idempotency_key))
    if existing:
        return exception_view(existing)
    if body.interest_snapshot_id != trip.current_interest_snapshot_id:
        raise JobError(409, "interest_snapshot_changed")
    offer = source_offer(session, trip, body.group, body.source_job_id)
    if not offer["allowed"]:
        raise JobError(422, "must_items_remain", blocking_must_items=offer["blocking_must_items"])
    row = CoverageException(trip_id=trip_id, group=body.group, interest_snapshot_id=body.interest_snapshot_id,
                            source_job_id=body.source_job_id, idempotency_key=body.idempotency_key,
                            provenance=body.provenance)
    session.add(row)
    trip.coverage_revision += 1
    session.flush()
    from bianliang.jobs.service import invalidate_stale_jobs

    invalidate_stale_jobs(session, trip_id, "coverage_exception_accepted")
    return exception_view(row)
