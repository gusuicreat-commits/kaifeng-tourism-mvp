from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import and_, select

from bianliang.content.models import CatalogItem
from bianliang.requirements.models import RequirementRevision
from bianliang.workspace.api import DatabaseSession, OwnerRef
from bianliang.workspace.models import BasketItem, Trip

router = APIRouter(prefix="/api/v2/me/trips", tags=["workspace"])


class TripSummary(BaseModel):
    trip_id: UUID
    lifecycle: Literal["draft", "confirmed", "in_progress", "finished"]
    updated_at: datetime
    title: str
    start_date: date | None
    end_date: date | None


def summaries(session, owner, *, current=False):
    first_title = select(CatalogItem.title).join(BasketItem, BasketItem.item_id == CatalogItem.item_id).where(
        BasketItem.trip_id == Trip.trip_id, BasketItem.removed_at.is_(None),
    ).order_by(BasketItem.added_revision).limit(1).scalar_subquery()
    stmt = select(Trip, RequirementRevision.document["dates"], first_title).outerjoin(RequirementRevision, and_(
        RequirementRevision.trip_id == Trip.trip_id, RequirementRevision.revision_no == Trip.requirement_revision,
    )).where(Trip.owner_ref == owner).order_by(Trip.updated_at.desc(), Trip.created_at.desc(), Trip.trip_id.desc())
    if current:
        stmt = stmt.where(Trip.lifecycle != "finished").limit(1)
    for trip, dates, first_item in session.execute(stmt):
        value = dates["value"] if dates and dates.get("state") == "value" else {}
        created = trip.created_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
        title = f"开封行程 · {first_item}" if first_item else f"{created} 创建的开封行程"
        yield TripSummary(trip_id=trip.trip_id, lifecycle=trip.lifecycle, updated_at=trip.updated_at,
                          title=title, start_date=value.get("start_date"), end_date=value.get("end_date"))


@router.get("")
def my_trips(owner: OwnerRef, session: DatabaseSession) -> list[TripSummary]:
    return list(summaries(session, owner))


@router.get("/current")
def current_trip(owner: OwnerRef, session: DatabaseSession) -> TripSummary | None:
    return next(summaries(session, owner, current=True), None)
