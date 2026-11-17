from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.service import is_current_input
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.workspace.api import DatabaseSession, OwnerRef
from bianliang.workspace.models import Trip

router = APIRouter(prefix="/api/v2", tags=["planning"])


def owned(session, model, identity, owner, error):
    record = session.scalar(select(model).join(Trip).where(
        model.__mapper__.primary_key[0] == identity, Trip.owner_ref == owner,
    ))
    if record is None:
        raise HTTPException(status_code=404, detail=error)
    return record


def columns(record):
    return {column.key: getattr(record, column.key) for column in record.__table__.columns}


@router.get("/candidates/{candidate_id}")
def get_candidate(candidate_id: UUID, owner: OwnerRef, session: DatabaseSession):
    candidate = owned(session, CandidatePlan, candidate_id, owner, "candidate_not_found")
    snapshot = session.get(PlanningInputSnapshot, candidate.input_snapshot_id)
    trip = session.get(Trip, candidate.trip_id)
    current = is_current_input(snapshot, trip)
    return {**columns(candidate), "is_current_input": current,
            "confirmable": current and candidate.status == "confirmable" and candidate.review["confirmable"]}


@router.get("/conflict-reports/{report_id}")
def get_conflict_report(report_id: UUID, owner: OwnerRef, session: DatabaseSession):
    return columns(owned(session, ConflictReport, report_id, owner, "conflict_report_not_found"))
