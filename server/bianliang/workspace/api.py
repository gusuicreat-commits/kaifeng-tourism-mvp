from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from bianliang.db import get_session
from bianliang.accounts.identity import get_owner_ref, get_purge_owner
from bianliang.workspace import schemas, service
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.coverage import AcceptCoverageException, accept_exception
from bianliang.workspace.traveler_notes import (
    ManualTravelerNote, TravelerNoteView, add_manual_note, notes_for, remove_manual_note,
)

router = APIRouter(prefix="/api/v2/trips", tags=["workspace"])
DatabaseSession = Annotated[Session, Depends(get_session)]


OwnerRef = Annotated[str, Depends(get_owner_ref, scope="function")]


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


@router.get("/{trip_id}/traveler-notes", response_model=list[TravelerNoteView])
def list_traveler_notes(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    service.get_trip(session, trip_id, owner_ref)
    return notes_for(session, trip_id)


@router.post("/{trip_id}/traveler-notes", status_code=201, response_model=TravelerNoteView)
def add_traveler_note(trip_id: UUID, body: ManualTravelerNote, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        trip = service.get_trip(session, trip_id, owner_ref, lock=True)
        return TravelerNoteView.model_validate(add_manual_note(session, trip, body.text))


@router.delete("/{trip_id}/traveler-notes/{note_id}", status_code=204)
def remove_traveler_note(trip_id: UUID, note_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        trip = service.get_trip(session, trip_id, owner_ref, lock=True)
        remove_manual_note(session, trip, note_id)
    return Response(status_code=204)


@router.get('/{trip_id}/deletion-preview')
def preview_deletion(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    from bianliang.workspace.purge import deletion_preview

    return deletion_preview(session, service.get_trip(session, trip_id, owner_ref, lock=True))


@router.delete('/{trip_id}', status_code=204)
def delete_trip(trip_id: UUID, expected_version: Annotated[str, Query(pattern=r'^[0-9a-f]{64}$')],
                owner: Annotated[str, Depends(get_purge_owner, scope='function')], session: DatabaseSession):
    from bianliang.workspace.purge import deletion_preview, purge_trip

    with transaction(session):
        trip = service.get_trip(session, trip_id, owner, lock=True)
        if expected_version != deletion_preview(session, trip)['expected_version']:
            raise WorkspaceError(409, 'deletion_preview_changed')
        purge_trip(session, trip)


@router.put("/{trip_id}/basket/items/{item_id}", response_model=schemas.TripView)
def put_item(
    trip_id: UUID, item_id: str, body: schemas.BasketItemWrite, owner_ref: OwnerRef, session: DatabaseSession,
    with_item_id: Annotated[str | None, Query(min_length=1)] = None,
) -> schemas.TripView:
    # with_item_id：美食页「去这家吃」把这道菜和这家店一起放进篮子（总纲第 6 节），同一事务里两项都成或都不成。
    with transaction(session):
        if with_item_id and with_item_id != item_id and service.active_item(session, trip_id, with_item_id) is None:
            trip = service.put_item(session, trip_id, owner_ref, with_item_id, schemas.BasketItemWrite(
                expected_revision=body.expected_revision, priority=body.priority))
            body = body.model_copy(update={"expected_revision": trip.basket_revision})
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
