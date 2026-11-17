from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from bianliang.db import get_session
from bianliang.workspace import schemas, service
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.coverage import AcceptCoverageException, accept_exception

router = APIRouter(prefix="/api/v2/trips", tags=["workspace"])
DatabaseSession = Annotated[Session, Depends(get_session)]


def get_owner_ref(owner: Annotated[str | None, Header(alias="X-BL-Owner", max_length=128)] = None) -> str:
    if owner is None or not owner.strip():
        raise HTTPException(status_code=401, detail="owner_required")
    return owner


OwnerRef = Annotated[str, Depends(get_owner_ref)]


@router.post("/{trip_id}/coverage-exceptions")
def accept_coverage_exception(trip_id: UUID, body: AcceptCoverageException, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return accept_exception(session, trip_id, owner_ref, body)


def workspace_error_handler(request: Request, error: WorkspaceError) -> JSONResponse:
    body = {"detail": error.detail}
    if error.current_revision is not None:
        body["current_revision"] = error.current_revision
    return JSONResponse(status_code=error.status_code, content=body)


@contextmanager
def transaction(session: Session) -> Iterator[None]:
    try:
        yield
        session.commit()
    except Exception:
        session.rollback()
        raise


@router.post("", status_code=201, response_model=schemas.TripView)
def create_trip(body: schemas.CreateTrip, owner_ref: OwnerRef, session: DatabaseSession) -> schemas.TripView:
    with transaction(session):
        trip = service.create_trip(session, owner_ref, body.city)
        return service.trip_view(session, trip)


@router.get("/{trip_id}", response_model=schemas.TripView)
def get_trip(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession) -> schemas.TripView:
    return service.trip_view(session, service.get_trip(session, trip_id, owner_ref))


@router.put("/{trip_id}/basket/items/{item_id}", response_model=schemas.TripView)
def put_item(
    trip_id: UUID, item_id: str, body: schemas.BasketItemWrite, owner_ref: OwnerRef, session: DatabaseSession,
) -> schemas.TripView:
    with transaction(session):
        trip = service.put_item(session, trip_id, owner_ref, item_id, body)
        return service.trip_view(session, trip)


@router.delete("/{trip_id}/basket/items/{item_id}", response_model=schemas.TripView)
def remove_item(
    trip_id: UUID, item_id: str, owner_ref: OwnerRef, session: DatabaseSession,
    expected_revision: Annotated[int, Query(ge=0)],
) -> schemas.TripView:
    with transaction(session):
        trip = service.remove_item(session, trip_id, owner_ref, item_id, expected_revision)
        return service.trip_view(session, trip)


@router.post("/{trip_id}/interests/confirm", response_model=schemas.InterestConfirmationView)
def confirm_interests(
    trip_id: UUID, body: schemas.ConfirmInterests, owner_ref: OwnerRef, session: DatabaseSession,
) -> schemas.InterestConfirmationView:
    with transaction(session):
        snapshot, trip = service.confirm_interests(session, trip_id, owner_ref, body.expected_revision)
        return schemas.InterestConfirmationView(
            snapshot=schemas.SnapshotView.model_validate(snapshot), trip=service.trip_view(session, trip),
        )


@router.get("/{trip_id}/interests/snapshots/{snapshot_id}", response_model=schemas.SnapshotView)
def get_snapshot(trip_id: UUID, snapshot_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    return service.get_snapshot(session, trip_id, owner_ref, snapshot_id)
