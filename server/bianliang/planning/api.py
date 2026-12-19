from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from bianliang.expenses.service import live_plan_expenses
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.service import can_preview_adjustment, is_current_input
from bianliang.planning.meals import frozen_meal_content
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
    offers = [row["coverage_exception_offer"] for row in candidate.coverage.values() if row.get("coverage_exception_offer")]
    content = frozen_meal_content(columns(candidate), snapshot.fact_snapshot)
    content.pop("transfer_overrides")
    job = session.get(PlanningJob, candidate.job_id)
    if job and candidate.status in {"draft", "confirmable"} and can_preview_adjustment(job, snapshot, trip):
        content.update(live_plan_expenses(session, trip, candidate.costs, snapshot, candidate.created_at, candidate.days))
    confirmable = bool(job and job.kind != "trial" and current and candidate.status == "confirmable" and candidate.review["confirmable"])
    stage_key = "stage_report" if candidate.variant == "default" else f"{candidate.variant}_stage_report"
    return {**content, "is_current_input": current,
            "stage_report": (job.result_ref or {}).get(stage_key, []) if job else [],
            "tradeoff_options": candidate.tradeoff_options if confirmable else [],
            "coverage_exception_offers": offers,
            "coverage_exception_offer": offers[0] if len(offers) == 1 else None,
            "interest_snapshot_id": snapshot.interest_snapshot_id,
            "confirmable": confirmable}


@router.get("/conflict-reports/{report_id}")
def get_conflict_report(report_id: UUID, owner: OwnerRef, session: DatabaseSession):
    from bianliang.workflow.models import ChangeProposal
    from bianliang.workflow.proposals import proposal_view

    report = owned(session, ConflictReport, report_id, owner, "conflict_report_not_found")
    proposals = list(session.scalars(select(ChangeProposal).where(ChangeProposal.conflict_report_id == report_id)
                                    .order_by(ChangeProposal.created_at, ChangeProposal.proposal_id)))
    snapshot = session.get(PlanningInputSnapshot, report.input_snapshot_id)
    return {**columns(report), "proposals": [proposal_view(row) for row in proposals],
            "is_current_input": is_current_input(snapshot, session.get(Trip, report.trip_id))}
