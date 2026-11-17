from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import JSONResponse

from bianliang.itinerary import confirmation, lifecycle, progress, schemas, view
from bianliang.itinerary.errors import ItineraryError
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction
from bianliang.workspace.service import get_trip

router = APIRouter(prefix="/api/v2/trips", tags=["itinerary"])
Clock = Annotated[datetime, Depends(view.current_time)]


def itinerary_error_handler(request: Request, error: ItineraryError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.body)


@router.post("/{trip_id}/itinerary/confirm", response_model=schemas.ConfirmationView, status_code=201)
def confirm_itinerary(trip_id: UUID, body: schemas.ConfirmItinerary, owner: OwnerRef,
                      session: DatabaseSession, response: Response):
    try:
        result, created = confirmation.confirm(session, trip_id, owner, body)
        response.status_code = 201 if created else 200
        return result
    except Exception:
        session.rollback()
        raise


@router.get("/{trip_id}/itinerary")
def get_itinerary(trip_id: UUID, owner: OwnerRef, session: DatabaseSession, now: Clock):
    return view.itinerary_view(session, trip_id, owner, now)


@router.get("/{trip_id}/itinerary/versions/{version_no}")
def get_version(trip_id: UUID, version_no: Annotated[int, Path(ge=1)], owner: OwnerRef, session: DatabaseSession, now: Clock):
    return view.itinerary_view(session, trip_id, owner, now, version_no)


@router.post("/{trip_id}/lifecycle")
def write_lifecycle(trip_id: UUID, body: schemas.LifecycleWrite, owner: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return lifecycle.change_lifecycle(session, trip_id, owner, body)


@router.post("/{trip_id}/progress-events", response_model=schemas.ProgressEventView, status_code=201)
def record_progress(trip_id: UUID, body: schemas.ProgressWrite, owner: OwnerRef, session: DatabaseSession, response: Response):
    with transaction(session):
        event, created = progress.record(session, trip_id, owner, body)
        response.status_code = 201 if created else 200
        return schemas.ProgressEventView.model_validate(event)


@router.get("/{trip_id}/progress-events", response_model=list[schemas.ProgressEventView])
def get_progress(trip_id: UUID, owner: OwnerRef, session: DatabaseSession):
    get_trip(session, trip_id, owner)
    return progress.events_for_trip(session, trip_id)
