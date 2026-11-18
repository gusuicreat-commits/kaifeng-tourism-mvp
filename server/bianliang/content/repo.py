from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, or_, select, tuple_
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.content.opening import REGULAR_KIND, opening_for_place

SHANGHAI = ZoneInfo("Asia/Shanghai")
STATUS_FIELDS = ("planning_status", "validation_status", "is_demo", "business_status", "publish_status")
TARGETS = {"place": m.Place, "program": m.Program, "food": m.Food, "vendor": m.Vendor}
FACT_TYPES = {
    m.Place: "place", m.Program: "program", m.Food: "food", m.Vendor: "vendor",
    m.PlaceEntrance: "entrance", m.PlaceHighlight: "highlight", m.PlaceFacility: "facility",
    m.ShowSession: "show_session", m.FoodSupply: "supply", m.OpeningRule: "open_rule",
    m.RegularOpeningRule: REGULAR_KIND,
}
EVIDENCE_ALIASES = {"food_supply": "supply", "opening_rule": "open_rule", "place_entrance": "entrance"}


def fact_key(fact: Any) -> tuple[str, str]:
    primary_key = next(iter(fact.__table__.primary_key.columns)).name
    return FACT_TYPES[type(fact)], getattr(fact, primary_key)


def evidence_map(session: Session, facts: list[Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    keys = {fact_key(fact) for fact in facts if fact is not None}
    result: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if not keys:
        return result
    keys.update((alias, object_id) for alias, original in EVIDENCE_ALIASES.items()
                for kind, object_id in list(keys) if kind == original)
    query = (
        select(m.FactEvidence.object_type, m.FactEvidence.object_id, m.Source)
        .join(m.Source, m.Source.source_id == m.FactEvidence.source_id)
        .where(tuple_(m.FactEvidence.object_type, m.FactEvidence.object_id).in_(keys))
        .where(m.FactEvidence.publish_status == "published", m.Source.publish_status == "published")
        .order_by(m.Source.source_id)
    )
    seen = set()
    for kind, object_id, source in session.execute(query):
        key = (EVIDENCE_ALIASES.get(kind, kind), object_id)
        if (*key, source.source_id) in seen:
            continue
        seen.add((*key, source.source_id))
        result.setdefault(key, []).append({key: getattr(source, key) for key in ("source_id", "name", "source_type", "url")})
    return result


def fact_ref(fact: Any, sources: dict) -> dict[str, Any]:
    return {"status": {key: getattr(fact, key) for key in STATUS_FIELDS},
            "sources": sources.get(fact_key(fact), [])}


def fact_view(fact: Any, sources: dict) -> dict[str, Any]:
    values = {}
    for column in fact.__table__.columns:
        if column.name in STATUS_FIELDS:
            continue
        value = getattr(fact, column.name)
        values[column.name] = value.astimezone(SHANGHAI) if isinstance(value, datetime) else value
    return {**values, **fact_ref(fact, sources)}


def has_coordinates(place: m.Place | None) -> bool:
    return place is not None and place.latitude is not None and place.longitude is not None


def place_ref(place: m.Place | None, sources: dict) -> dict[str, Any] | None:
    if place is None:
        return None
    return {"place_id": place.place_id, "name": place.name,
            "has_coordinates": has_coordinates(place), **fact_ref(place, sources)}


def catalog_fields(item: m.CatalogItem) -> dict[str, Any]:
    return {key: getattr(item, key) for key in ("item_id", "item_type", "title", "category", "summary")}


def alias_matches(column: Any, pattern: str) -> Any:
    aliases = func.unnest(column).table_valued("value").render_derived(name="object_aliases")
    return exists(select(1).select_from(aliases).where(aliases.c.value.ilike(pattern, escape="\\")))


def food_vendor_counts():
    return (select(m.FoodSupply.food_id, func.count(func.distinct(m.FoodSupply.vendor_id)).label("vendor_count"))
            .join(m.Vendor, m.Vendor.vendor_id == m.FoodSupply.vendor_id)
            .where(m.FoodSupply.publish_status == "published", m.Vendor.publish_status == "published")
            .group_by(m.FoodSupply.food_id).subquery())


def list_catalog(session: Session, item_type: str | None, q: str | None, limit: int, offset: int, *,
                 has_vendor: bool | None = None, include_vendors: bool = True) -> dict[str, Any]:
    counts = food_vendor_counts()
    query = (
        select(m.CatalogItem, m.Program, m.Food, m.Vendor, m.Place, counts.c.vendor_count)
        .outerjoin(m.Program, m.Program.program_id == m.CatalogItem.program_id)
        .outerjoin(m.Food, m.Food.food_id == m.CatalogItem.food_id)
        .outerjoin(m.Vendor, m.Vendor.vendor_id == m.CatalogItem.vendor_id)
        .outerjoin(m.Place, m.Place.place_id == func.coalesce(m.CatalogItem.place_id, m.Program.place_id, m.Vendor.place_id))
        .outerjoin(counts, counts.c.food_id == m.CatalogItem.food_id)
        .where(m.CatalogItem.publish_status == "published")
        .where(or_(
            (m.CatalogItem.item_type == "place") & (m.Place.publish_status == "published"),
            (m.CatalogItem.item_type == "program") & (m.Program.publish_status == "published"),
            (m.CatalogItem.item_type == "food") & (m.Food.publish_status == "published"),
            (m.CatalogItem.item_type == "vendor") & (m.Vendor.publish_status == "published"),
        ))
    )
    if item_type:
        query = query.where(m.CatalogItem.item_type == item_type)
    if not include_vendors:
        query = query.where(m.CatalogItem.item_type != "vendor")
    if has_vendor is not None:
        query = query.where(or_(m.CatalogItem.item_type != "food", counts.c.vendor_count.is_not(None)
                                if has_vendor else counts.c.vendor_count.is_(None)))
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(or_(
            m.CatalogItem.title.ilike(pattern, escape="\\"),
            m.CatalogItem.item_type.in_(("place", "vendor")) & alias_matches(m.Place.aliases, pattern),
            (m.CatalogItem.item_type == "program") & alias_matches(m.Program.aliases, pattern),
            (m.CatalogItem.item_type == "food") & alias_matches(m.Food.aliases, pattern),
        ))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.execute(query.order_by(m.CatalogItem.sort_order.asc().nulls_last(), m.CatalogItem.item_id)
                           .limit(limit).offset(offset)).all()
    facts = [fact for _, *objects, _ in rows for fact in objects if fact is not None]
    sources = evidence_map(session, facts)
    items = []
    for item, program, food, vendor, place, vendor_count in rows:
        fact = {"place": place, "program": program, "food": food, "vendor": vendor}[item.item_type]
        items.append({**catalog_fields(item), **fact_ref(fact, sources),
                      "vendor_count": (vendor_count or 0) if food else None,
                      "cover": next((media for media in item.media if media.get("kind") == "image"), None),
                      "place": place_ref(place, sources),
                      "data_level": {"has_coordinates": has_coordinates(place),
                                     "has_description": bool(getattr(fact, "description", None)),
                                     "has_media": bool(item.media)}})
    return {"items": items, "total": total}


def session_window(query, window_start, window_end):
    clock = func.to_char(func.timezone("Asia/Shanghai", m.ShowSession.starts_at), "HH24:MI")
    if window_start is not None:
        query = query.where(clock >= window_start)
    if window_end is not None:
        query = query.where(clock < window_end)
    return query


def sessions_for_date(session: Session, program_id: str, business_date: date,
                      window_start: str | None = None, window_end: str | None = None) -> dict[str, Any]:
    base = select(m.ShowSession).where(m.ShowSession.program_id == program_id,
                                      m.ShowSession.publish_status == "published")
    dated = session_window(base.where(m.ShowSession.business_date == business_date), window_start, window_end)
    rows = list(session.scalars(dated
                               .order_by(m.ShowSession.starts_at, m.ShowSession.session_id)))
    dates = []
    if not rows:
        known_dates = select(m.ShowSession.business_date).where(
            m.ShowSession.program_id == program_id, m.ShowSession.publish_status == "published"
        ).distinct().subquery()
        dates = list(session.scalars(select(known_dates.c.business_date).order_by(
            func.abs(known_dates.c.business_date - business_date), known_dates.c.business_date
        ).limit(3)))
    sources = evidence_map(session, rows)
    return {"date": business_date, "items": [fact_view(row, sources) for row in rows],
            "availability": "listed" if rows else ("no_sessions_in_window" if business_date in dates else "no_sessions_for_date"),
            "nearest_known_dates": dates}


def sessions_at_place(session: Session, place_id: str, business_date: date,
                      window_start: str | None = None, window_end: str | None = None) -> dict[str, Any]:
    descendants = select(m.Place.place_id).where(m.Place.place_id == place_id).cte("session_places", recursive=True)
    descendants = descendants.union(select(m.Place.place_id).join(
        descendants, m.Place.parent_place_id == descendants.c.place_id))
    locations = select(descendants.c.place_id)
    base = (select(m.CatalogItem.item_id, m.CatalogItem.title, m.ShowSession.starts_at, m.ShowSession.ends_at)
            .join(m.Program, m.Program.program_id == m.ShowSession.program_id)
            .join(m.CatalogItem, m.CatalogItem.program_id == m.Program.program_id)
            .where(m.ShowSession.publish_status == "published", m.Program.publish_status == "published",
                   m.CatalogItem.publish_status == "published",
                   or_(m.Program.place_id.in_(locations), m.ShowSession.stage_place_id.in_(locations))))
    dated = session_window(base.where(m.ShowSession.business_date == business_date), window_start, window_end)
    rows = session.execute(dated.order_by(m.ShowSession.starts_at, m.CatalogItem.item_id, m.ShowSession.session_id)).all()
    dates = []
    if not rows:
        known = base.with_only_columns(m.ShowSession.business_date).distinct().subquery()
        dates = list(session.scalars(select(known.c.business_date).order_by(
            func.abs(known.c.business_date - business_date), known.c.business_date).limit(3)))
    programs, counts = {}, {"morning": 0, "afternoon": 0, "evening": 0}
    for item_id, title, start, end in rows:
        group = programs.setdefault(item_id, {"item_id": item_id, "title": title, "starts": [], "ends_known": True})
        group["ends_known"] = group["ends_known"] and end is not None
        clock = start.astimezone(SHANGHAI).strftime("%H:%M")
        group["starts"].append(clock)
        counts["morning" if clock < "12:00" else "afternoon" if clock < "18:00" else "evening"] += 1
    items = sorted(programs.values(), key=lambda row: (row["starts"][0], row["item_id"]))
    truncated = len(items) > 25
    return {"date": business_date, "items": items[:25], "total_sessions": len(rows), "period_counts": counts,
            "truncated": truncated, **({"hint": "请用 window_start / window_end 缩小时段"} if truncated else {}),
            "availability": "listed" if rows else ("no_sessions_in_window" if business_date in dates else "no_sessions_for_date"),
            "nearest_known_dates": dates}


def opening_for_date(session: Session, place: m.Place, business_date: date) -> dict[str, Any]:
    rules, records = opening_for_place(session, place.place_id, business_date, include_demo=True)
    sources = evidence_map(session, records)
    items = []
    for rule in rules:
        kind = REGULAR_KIND if rule["basis"] == "regular" else "open_rule"
        linked = {source["source_id"]: source for identity in rule["rule_ids"]
                  for source in sources.get((kind, identity), [])}
        items.append({**rule, "status": {key: rule[key] for key in STATUS_FIELDS}, "sources": list(linked.values())})
    return {"date": business_date, "items": items,
            "availability": "listed" if items else "no_rule_for_date",
            "hours_text": place.business_hours_text,
            "hours_text_note": "营业时间原文，未展开成当天事实" if place.business_hours_text else None}


def place_detail(session: Session, place: m.Place, business_date: date) -> dict[str, Any]:
    related = {}
    for key, model, order in (("entrances", m.PlaceEntrance, m.PlaceEntrance.entrance_id),
                              ("highlights", m.PlaceHighlight, m.PlaceHighlight.sort_order.asc().nulls_last()),
                              ("facilities", m.PlaceFacility, m.PlaceFacility.facility_id)):
        related[key] = list(session.scalars(select(model).where(
            model.place_id == place.place_id, model.publish_status == "published"
        ).order_by(order)))
    descendants = select(m.Place.place_id).where(m.Place.place_id == place.place_id).cte("descendants", recursive=True)
    descendants = descendants.union(select(m.Place.place_id).join(
        descendants, m.Place.parent_place_id == descendants.c.place_id
    ))
    programs = list(session.scalars(select(m.Program).where(
        m.Program.place_id.in_(select(descendants.c.place_id)), m.Program.publish_status == "published"
    ).order_by(m.Program.name, m.Program.program_id)))
    sources = evidence_map(session, [place, *programs, *(row for rows in related.values() for row in rows)])
    return {**fact_view(place, sources),
            **{key: [fact_view(row, sources) for row in rows] for key, rows in related.items()},
            "programs": [{**{key: getattr(program, key) for key in (
                "program_id", "place_id", "name", "stage_name", "schedule_text"
            )}, **fact_ref(program, sources)} for program in programs],
            "opening": opening_for_date(session, place, business_date)}


def food_supplies(session: Session, food_id: str, business_date: date | None = None) -> list[dict[str, Any]]:
    rows = session.execute(select(m.FoodSupply, m.Vendor, m.Place)
                           .join(m.Vendor, m.Vendor.vendor_id == m.FoodSupply.vendor_id)
                           .outerjoin(m.Place, m.Place.place_id == m.Vendor.place_id)
                           .where(m.FoodSupply.food_id == food_id, m.FoodSupply.publish_status == "published",
                                  m.Vendor.publish_status == "published")
                           .order_by(m.Vendor.vendor_id, m.FoodSupply.supply_id)).all()
    sources = evidence_map(session, [fact for row in rows for fact in row if fact is not None])
    openings = {place.place_id: opening_for_date(session, place, business_date)
                for place in {place for _, _, place in rows if place is not None}} if business_date else {}
    return [{"supply_id": supply.supply_id, "vendor_id": vendor.vendor_id,
             "vendor_name": place.name if place else vendor.vendor_id, "place": place_ref(place, sources),
             **({"address": place.address if place else None, "price_band_text": vendor.price_band_text,
                 "opening": openings.get(vendor.place_id), "planning_note": supply.planning_note} if business_date else {}),
             "evidence_note": supply.evidence_note, **fact_ref(supply, sources)} for supply, vendor, place in rows]


def vendor_foods(session: Session, vendor_id: str) -> list[dict[str, Any]]:
    rows = session.execute(select(m.FoodSupply, m.Food).join(m.Food, m.Food.food_id == m.FoodSupply.food_id)
                           .where(m.FoodSupply.vendor_id == vendor_id, m.FoodSupply.publish_status == "published",
                                  m.Food.publish_status == "published")
                           .order_by(m.Food.food_id, m.FoodSupply.supply_id)).all()
    sources = evidence_map(session, [fact for row in rows for fact in row])
    return [{**fact_view(food, sources), "supply": {"supply_id": supply.supply_id,
             "evidence_note": supply.evidence_note, "planning_note": supply.planning_note,
             **fact_ref(supply, sources)}} for supply, food in rows]


def get_catalog_item(session: Session, item_id: str, business_date: date) -> dict[str, Any] | None:
    item = session.scalar(select(m.CatalogItem).where(m.CatalogItem.item_id == item_id,
                                                   m.CatalogItem.publish_status == "published"))
    if item is None:
        return None
    fact = session.get(TARGETS[item.item_type], getattr(item, f"{item.item_type}_id"))
    if fact is None or fact.publish_status != "published":
        return None
    place = session.get(m.Place, fact.place_id) if getattr(fact, "place_id", None) else None
    sources = evidence_map(session, [fact, place])
    if item.item_type == "place":
        detail = place_detail(session, fact, business_date)
    else:
        detail = fact_view(fact, sources)
        if item.item_type == "program":
            detail.update(place=place_ref(place, sources), sessions=sessions_for_date(session, fact.program_id, business_date))
        elif item.item_type == "food":
            detail["supplies"] = food_supplies(session, fact.food_id, business_date)
        else:
            detail.update(place=place_ref(place, sources), foods=vendor_foods(session, fact.vendor_id),
                          opening=opening_for_date(session, place, business_date) if place else None)
    return {**catalog_fields(item), **detail, "media": item.media}
