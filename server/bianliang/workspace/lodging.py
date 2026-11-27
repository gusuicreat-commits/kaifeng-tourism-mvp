from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import select

from bianliang.content.models import CatalogItem, Place, ShowSession, TicketProduct
from bianliang.providers.models import ProviderSnapshot
from bianliang.requirements.errors import RequirementError
from bianliang.requirements.service import current_document, dates_value
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.lodging_models import OvernightChoice, TripCommitment
from bianliang.workspace.service import get_trip


def columns(row):
    return {column.key: getattr(row, column.key) for column in row.__table__.columns}


def choices(session, trip_id):
    return list(session.scalars(select(OvernightChoice).where(OvernightChoice.trip_id == trip_id)
                               .order_by(OvernightChoice.night_date)))


def commitments(session, trip_id):
    return list(session.scalars(select(TripCommitment).where(TripCommitment.trip_id == trip_id)
                               .order_by(TripCommitment.date, TripCommitment.commitment_id)))


def check_date(session, trip, day, *, night=False):
    dates = dates_value(current_document(session, trip))
    if not dates or not date.fromisoformat(dates["start_date"]) <= day <= date.fromisoformat(dates["end_date"]):
        raise RequirementError(422, "outside_dates")
    if night and day == date.fromisoformat(dates["end_date"]):
        raise RequirementError(422, "last_day_is_not_overnight")


def lock_revision(session, trip_id, owner, expected):
    trip = get_trip(session, trip_id, owner, lock=True)
    if expected != trip.lodging_revision:
        raise WorkspaceError(409, "lodging_revision_conflict", current_revision=trip.lodging_revision)
    return trip


def changed(session, trip, dates, *, nights=()):
    from bianliang.planning.input_adjustments import queue_adjustment

    trip.lodging_revision += 1
    session.flush()
    adjustment = queue_adjustment(session, trip, lodging_dates=map(str, dates), overnight_nights=map(str, nights),
                                  reason="lodging_changed")
    return {"lodging_revision": trip.lodging_revision, "adjustment": adjustment}


def confirm_recommended_stays(session, trip, days):
    recommended = [day["overnight"] for day in days if day.get("overnight", {}).get("selection") == "system_recommended"]
    if not recommended:
        return
    trip.lodging_revision += 1
    for stay in recommended:
        night = date.fromisoformat(stay["night_date"])
        provenance = {"source": "plan_confirmation", "hotel_id": stay["hotel_id"],
                      "quoted_at": stay["quoted_at"], "booking_url": stay.get("booking_url")}
        if "coordinate_basis" in stay:
            provenance["coordinate_basis"] = stay["coordinate_basis"]
        row = OvernightChoice(trip_id=trip.trip_id, night_date=night, kind="hotel_candidate",
                              place=stay["place"], quote=stay["quote"], booked=False, provenance=provenance,
                              provider_snapshot_id=UUID(stay["provider_snapshot_id"]), revision=trip.lodging_revision)
        session.add(row)
        stay.update(selection="selected", provenance=provenance)
        stay.pop("alternatives", None)


def put_overnight(session, trip_id, owner, night, body):
    trip = lock_revision(session, trip_id, owner, body.expected_lodging_revision)
    check_date(session, trip, night, night=True)
    if body.place.place_id and session.get(Place, body.place.place_id) is None:
        raise RequirementError(422, "unknown_place")
    if body.provider_snapshot_id:
        snapshot = session.get(ProviderSnapshot, body.provider_snapshot_id)
        if (snapshot is None or snapshot.trip_id not in (None, trip_id) or snapshot.provider != "flyai" or snapshot.capability != "hotel_search"
                or snapshot.params.get("check_in") != night.isoformat()):
            raise RequirementError(422, "invalid_hotel_snapshot")
    row = session.scalar(select(OvernightChoice).where(OvernightChoice.trip_id == trip_id, OvernightChoice.night_date == night))
    updates = {**body.model_dump(mode="python", exclude={"expected_lodging_revision", "place", "quote"}),
               "place": body.place.model_dump(mode="json"), "quote": body.quote.model_dump(mode="json"),
               "booked": body.kind == "user_booked"}
    if row and all(getattr(row, key) == val for key, val in updates.items()):
        return {"lodging_revision": trip.lodging_revision, "overnight": columns(row)}
    if row is None:
        row = OvernightChoice(trip_id=trip_id, night_date=night)
        session.add(row)
    for key, val in updates.items():
        setattr(row, key, val)
    row.revision = trip.lodging_revision + 1
    return {**changed(session, trip, (night, night + timedelta(days=1)), nights=(night,)), "overnight": columns(row)}


def delete_overnight(session, trip_id, owner, night, expected):
    trip = lock_revision(session, trip_id, owner, expected)
    check_date(session, trip, night, night=True)
    row = session.scalar(select(OvernightChoice).where(OvernightChoice.trip_id == trip_id, OvernightChoice.night_date == night))
    if row is None:
        raise WorkspaceError(404, "overnight_not_found")
    session.delete(row)
    return changed(session, trip, (night, night + timedelta(days=1)), nights=(night,))


def put_commitment(session, trip_id, owner, identity, body):
    trip = lock_revision(session, trip_id, owner, body.expected_lodging_revision)
    check_date(session, trip, body.date)
    item = session.get(CatalogItem, body.item_id)
    if item is None:
        raise RequirementError(422, "unknown_catalog_item")
    if body.session_id is not None:
        show = session.get(ShowSession, body.session_id)
        if show is None or show.business_date != body.date or show.program_id != item.program_id:
            raise RequirementError(422, "session_date_or_item_mismatch")
    if body.ticket_product_id is not None and session.get(TicketProduct, body.ticket_product_id) is None:
        raise RequirementError(422, "unknown_ticket_product")
    row = session.get(TripCommitment, identity)
    if row is not None and row.trip_id != trip_id:
        raise WorkspaceError(404, "commitment_not_found")
    updates = body.model_dump(exclude={"expected_lodging_revision"})
    if row and all(getattr(row, key) == val for key, val in updates.items()):
        return {"lodging_revision": trip.lodging_revision, "commitment": columns(row)}
    affected = (row.date, body.date) if row else (body.date,)
    if row is None:
        row = TripCommitment(commitment_id=identity, trip_id=trip_id)
        session.add(row)
    for key, val in updates.items():
        setattr(row, key, val)
    row.revision = trip.lodging_revision + 1
    return {**changed(session, trip, affected), "commitment": columns(row)}


def delete_commitment(session, trip_id, owner, identity, expected):
    trip = lock_revision(session, trip_id, owner, expected)
    row = session.get(TripCommitment, identity)
    if row is None or row.trip_id != trip_id:
        raise WorkspaceError(404, "commitment_not_found")
    session.delete(row)
    return changed(session, trip, (row.date,))
