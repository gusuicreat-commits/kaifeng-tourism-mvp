from functools import lru_cache

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.content.maintenance.records import MODELS, canonical, get_record
from bianliang.workspace.models import FactGap


def object_name(session: Session, object_type: str, object_id: str) -> str | None:
    kind = "catalog_item" if object_type == "trip" else canonical(object_type)
    row = get_record(session, kind, object_id) if kind in MODELS else None
    if isinstance(row, m.CatalogItem):
        return row.title
    if isinstance(row, (m.ShowSession, m.RegularShowSession)):
        row = session.get(m.Program, row.program_id)
    if isinstance(row, m.Vendor):
        row = session.get(m.Place, row.place_id) if row.place_id else None
    return getattr(row, "name", None)


def list_fact_gaps(session: Session, status: str) -> list[dict]:
    fields = (FactGap.object_type, FactGap.object_id, FactGap.target_date,
              FactGap.field, FactGap.reason, FactGap.requirement)
    affected_trips = func.count(FactGap.trip_id.distinct()).label("affected_trips")
    first_seen_at = func.min(FactGap.created_at).label("first_seen_at")
    query = (
        select(*fields, affected_trips, first_seen_at)
        .where(FactGap.status == status)
        .group_by(*fields)
        .order_by((FactGap.requirement == "blocking").desc(), affected_trips.desc(), first_seen_at, *fields)
    )

    @lru_cache(maxsize=None)
    def name_for(object_type: str, object_id: str) -> str | None:
        return object_name(session, object_type, object_id)

    items = []
    for row in session.execute(query).mappings():
        item = dict(row)
        item["object_name"] = name_for(row.object_type, row.object_id)
        # Trip-scoped gaps can use a private input snapshot ID, and transfers can contain visitor coordinates.
        if (row.object_type == "trip" and item["object_name"] is None
                or row.object_type == "location_pair" and "coordinates:" in row.object_id):
            item["object_id"] = None
        items.append(item)
    return items
