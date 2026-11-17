from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query

from bianliang.providers.api import Providers
from bianliang.requirements.errors import RequirementError
from bianliang.workspace import lodging, lodging_schemas as schemas
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction
from bianliang.workspace.service import get_trip

router = APIRouter(prefix="/api/v2/trips", tags=["lodging"])


def current_date() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


@router.get("/{trip_id}/hotel-options")
def hotel_options(trip_id: UUID, night: date, adults: Annotated[int, Query(ge=1, le=20)],
                  owner: OwnerRef, session: DatabaseSession, service: Providers,
                  max_price: Annotated[Decimal | None, Query(gt=0, max_digits=10, decimal_places=2)] = None):
    trip = get_trip(session, trip_id, owner)
    lodging.check_date(session, trip, night, night=True)
    if night < current_date():
        raise RequirementError(422, "night_in_past")
    result = service.flyai.flyai_hotel_search(night, night + timedelta(days=1), adults, max_price)
    session.commit()
    data = result.model_dump(mode="json")
    if result.data:
        data["data"] = {**result.data, "booked": False,
                        "hotels": [{**row, "booked": False} for row in result.data.get("hotels", [])]}
    return data


@router.put("/{trip_id}/overnights/{night}")
def put_overnight(trip_id: UUID, night: date, body: schemas.OvernightWrite, owner: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return lodging.put_overnight(session, trip_id, owner, night, body)


@router.delete("/{trip_id}/overnights/{night}")
def delete_overnight(trip_id: UUID, night: date, owner: OwnerRef, session: DatabaseSession,
                     expected_lodging_revision: Annotated[int, Query(ge=0)]):
    with transaction(session):
        return lodging.delete_overnight(session, trip_id, owner, night, expected_lodging_revision)


@router.put("/{trip_id}/commitments/{commitment_id}")
def put_commitment(trip_id: UUID, commitment_id: UUID, body: schemas.CommitmentWrite, owner: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return lodging.put_commitment(session, trip_id, owner, commitment_id, body)


@router.delete("/{trip_id}/commitments/{commitment_id}")
def delete_commitment(trip_id: UUID, commitment_id: UUID, owner: OwnerRef, session: DatabaseSession,
                      expected_lodging_revision: Annotated[int, Query(ge=0)]):
    with transaction(session):
        return lodging.delete_commitment(session, trip_id, owner, commitment_id, expected_lodging_revision)
