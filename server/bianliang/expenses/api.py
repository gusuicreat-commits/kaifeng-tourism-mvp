from uuid import UUID

from fastapi import APIRouter

from bianliang.expenses import schemas, service
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction
from bianliang.workspace.service import get_trip

router = APIRouter(prefix="/api/v2/trips", tags=["expenses"])


@router.post("/{trip_id}/expenses", status_code=201, response_model=schemas.ExpenseCreated)
def record_expense(trip_id: UUID, body: schemas.ExpenseWrite, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return service.record_expense(session, trip_id, owner_ref, body)


@router.get("/{trip_id}/expenses", response_model=schemas.ExpenseList)
def get_expenses(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    return service.expenses_view(session, get_trip(session, trip_id, owner_ref))


@router.get("/{trip_id}/budget-summary", response_model=schemas.BudgetSummary)
def get_budget_summary(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession, candidate_id: UUID | None = None):
    return service.budget_summary(session, get_trip(session, trip_id, owner_ref), candidate_id)
