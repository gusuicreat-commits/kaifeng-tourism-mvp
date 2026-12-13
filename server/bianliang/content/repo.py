from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, exists, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.content.opening import REGULAR_KIND, local_datetime, opening_for_place, opening_record
from bianliang.content.popularity import in_hot_area, popularity_order
from bianliang.content.program_duration_facts import load_show_duration_facts
from bianliang.content.show_schedule import SHOW_KIND, SHOW_NOTE, regular_selection, sessions_on
from bianliang.planning.facts import Facts
from bianliang.planning.show_durations import ShowDurations
from bianliang.time_words import SHOW_WINDOWS

SHANGHAI = ZoneInfo("Asia/Shanghai")
STATUS_FIELDS = ("planning_status", "validation_status", "is_demo", "business_status", "publish_status")
TARGETS = {"place": m.Place, "program": m.Program, "food": m.Food, "vendor": m.Vendor}
FACT_TYPES = {
    m.Place: "place", m.Program: "program", m.Food: "food", m.Vendor: "vendor",
    m.PlaceEntrance: "entrance", m.PlaceHighlight: "highlight", m.PlaceFacility: "facility",
    m.ShowSession: "show_session", m.FoodSupply: "supply", m.OpeningRule: "open_rule",
    m.RegularOpeningRule: REGULAR_KIND, m.RegularShowSession: SHOW_KIND,
    m.ProgramTicketInclusion: "program_ticket_inclusion",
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
    # 维护员撤回或尚未发布的地点不公开坐标和地址（门店仍可公开时也一样）。
    public = place.publish_status == "published"
    return {"place_id": place.place_id, "name": place.name,
            "longitude": place.longitude if public else None, "latitude": place.latitude if public else None,
            "coordinate_system": place.coordinate_system, "address": place.address if public else None,
            "has_coordinates": public and has_coordinates(place), **fact_ref(place, sources)}


def catalog_fields(item: m.CatalogItem) -> dict[str, Any]:
    return {key: getattr(item, key) for key in ("item_id", "item_type", "title", "category", "summary")}


def alias_matches(column: Any, pattern: str) -> Any:
    aliases = func.unnest(column).table_valued("value").render_derived(name="object_aliases")
    return exists(select(1).select_from(aliases).where(aliases.c.value.ilike(pattern, escape="\\")))


def food_vendor_counts():
    vendors = func.count(func.distinct(m.FoodSupply.vendor_id))
    return (select(m.FoodSupply.food_id, vendors.label("vendor_count"),
                   vendors.filter(in_hot_area()).label("hot_vendor_count"))
            .join(m.Vendor, m.Vendor.vendor_id == m.FoodSupply.vendor_id)
            .outerjoin(m.Place, (m.Place.place_id == m.Vendor.place_id) & (m.Place.publish_status == "published"))
            .where(m.FoodSupply.publish_status == "published", m.Vendor.publish_status == "published")
            .group_by(m.FoodSupply.food_id).subquery())


def published_programs():
    return (select(m.Program, m.CatalogItem.item_id)
            .join(m.CatalogItem, m.CatalogItem.program_id == m.Program.program_id)
            .where(m.Program.publish_status == "published", m.CatalogItem.publish_status == "published",
                   m.Program.business_status.not_in(("cancelled", "closed", "superseded"))))


def place_program_counts(session: Session, place_ids: list[str]) -> dict[str, int]:
    if not place_ids:
        return {}
    descendants = select(m.Place.place_id.label("root_id"), m.Place.place_id).where(
        m.Place.place_id.in_(place_ids)).cte("program_places", recursive=True)
    descendants = descendants.union(select(descendants.c.root_id, m.Place.place_id).join(
        descendants, m.Place.parent_place_id == descendants.c.place_id))
    programs = published_programs().with_only_columns(m.Program.place_id, m.Program.program_id).subquery()
    counts = (select(descendants.c.root_id, func.count(func.distinct(programs.c.program_id)))
              .join(programs, programs.c.place_id == descendants.c.place_id).group_by(descendants.c.root_id))
    return dict(session.execute(counts).tuples().all())


def list_catalog(session: Session, item_type: str | None, q: str | None, limit: int, offset: int, *,
                 has_vendor: bool | None = None, include_vendors: bool = True,
                 include_programs: bool = True) -> dict[str, Any]:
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
    if not include_programs:
        query = query.where(m.CatalogItem.item_type != "program")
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
    order = (*popularity_order(counts.c.vendor_count, counts.c.hot_vendor_count),
             m.CatalogItem.sort_order.asc().nulls_last(), m.CatalogItem.item_id)
    rows = session.execute(query.order_by(*order)
                           .limit(limit).offset(offset)).all()
    facts = [fact for _, *objects, _ in rows for fact in objects if fact is not None]
    sources = evidence_map(session, facts)
    program_counts = place_program_counts(session, [item.place_id for item, *_ in rows if item.item_type == "place"])
    items = []
    for item, program, food, vendor, place, vendor_count in rows:
        fact = {"place": place, "program": program, "food": food, "vendor": vendor}[item.item_type]
        items.append({**catalog_fields(item), **fact_ref(fact, sources),
                      "vendor_count": (vendor_count or 0) if food else None,
                      "program_count": program_counts.get(item.place_id, 0) if item.item_type == "place" else None,
                      "cover": next((media for media in item.media if media.get("kind") == "image"), None),
                      "place": place_ref(place, sources),
                      "data_level": {"has_coordinates": has_coordinates(place),
                                     "has_description": bool(getattr(fact, "description", None)),
                                     "has_media": bool(item.media)}})
    return {"items": items, "total": total}


def session_rows(session, program_ids, day, *, with_sources=False):
    def records(model, condition):
        key = next(iter(model.__table__.primary_key.columns)).key
        return {str(getattr(row, key)): opening_record(row) for row in session.scalars(select(model).where(condition))}

    daily = session.execute(select(m.ShowSession, m.Place.name)
        .outerjoin(m.Place, (m.Place.place_id == m.ShowSession.stage_place_id) & (m.Place.publish_status == "published"))
        .where(m.ShowSession.program_id.in_(program_ids), m.ShowSession.business_date == day,
               m.ShowSession.publish_status == "published")).all()
    sources = evidence_map(session, [row for row, _ in daily]) if with_sources else {}
    rules = records(m.RegularShowSession, m.RegularShowSession.program_id.in_(program_ids)
                    & (m.RegularShowSession.valid_from <= day)
                    & (m.RegularShowSession.valid_to.is_(None) | (m.RegularShowSession.valid_to >= day)))
    data = {"session": {row.session_id: {**opening_record(row), "stage_name": name} for row, name in daily}, SHOW_KIND: rules}
    if rules:
        programs = records(m.Program, m.Program.program_id.in_({row["program_id"] for row in rules.values()}))
        ancestors = select(m.Place.place_id, m.Place.parent_place_id).where(m.Place.place_id.in_(
            {row["place_id"] for row in programs.values()} | {row["stage_place_id"] for row in rules.values()})).cte("show_ancestors", recursive=True)
        ancestors = ancestors.union(select(m.Place.place_id, m.Place.parent_place_id).join(
            ancestors, ancestors.c.parent_place_id == m.Place.place_id))
        places = records(m.Place, m.Place.place_id.in_(select(ancestors.c.place_id)))
        openings = records(m.OpeningRule, m.OpeningRule.place_id.in_(places) & (m.OpeningRule.business_date == day))
        regular = records(m.RegularOpeningRule, m.RegularOpeningRule.place_id.in_(places))
        evidence = records(m.FactEvidence, m.FactEvidence.object_id.in_([*places, *openings, *regular]))
        source_ids = {row["source_id"] for row in (*rules.values(), *evidence.values())}
        data.update(program=programs, place=places, opening_rule=openings, regular_opening_rule=regular,
                    evidence=evidence, source=records(m.Source, m.Source.source_id.in_(source_ids)))
    facts = Facts(data)
    views, gaps = defaultdict(list), {}
    for program_id in program_ids:
        rows, gap = sessions_on(facts, program_id, day)
        if gap:
            gaps[program_id] = gap
        for row in rows:
            linked = sources.get(("show_session", row["session_id"]), [])
            basis = row.get("schedule_basis", "dated")
            if basis == "regular":
                stage = data["place"].get(row["stage_place_id"])
                row["stage_name"] = stage["name"] if stage and stage["publish_status"] == "published" else None
            if with_sources and basis == "regular":
                linked = [{key: data["source"][source_id][key] for key in ("source_id", "name", "source_type", "url")}
                          for source_id in sorted({rules[key]["source_id"] for key in row["regular_rule_ids"]})]
            views[program_id].append({**row, "schedule_basis": basis, "sources": linked,
                                      "status": {key: row[key] for key in STATUS_FIELDS},
                                      **({"schedule_note": SHOW_NOTE} if basis == "regular" else {}),
                                      **{key: local_datetime(row[key]) for key in ("starts_at", "ends_at", "admission_deadline")}})
        views[program_id].sort(key=lambda row: (row["starts_at"] is None, row["starts_at"], row["session_id"]))
    return views, gaps


def changed_regular_sessions(session, day, activities):
    selected = [row for row in activities if row.get("schedule_basis") == "regular"]
    if not selected:
        return []
    views, _ = session_rows(session, {row["program_id"] for row in selected}, day)
    current = {row["session_id"]: row for group in views.values() for row in group if row["schedule_basis"] == "regular"}
    changed = []
    for activity in selected:
        row = current.get(activity["session_id"])
        if not row or regular_selection(row) != activity["regular_selection"]:
            changed.append(activity["activity_id"])
    return changed


def in_clock_window(row, start, end):
    if row["starts_at"] is None:
        return start is None and end is None
    clock = row["starts_at"].strftime("%H:%M")
    return (start is None or start <= clock) and (end is None or clock < end)


def nearest_dates(session, query, day):
    known = query.distinct().subquery()
    return list(session.scalars(select(known.c.business_date).order_by(
        func.abs(known.c.business_date - day), known.c.business_date).limit(3)))


def sessions_for_date(session: Session, program_id: str, business_date: date,
                      window_start: str | None = None, window_end: str | None = None) -> dict[str, Any]:
    views, gaps = session_rows(session, [program_id], business_date, with_sources=True)
    items = [row for row in views[program_id] if in_clock_window(row, window_start, window_end)]
    dates = [] if items else nearest_dates(session, select(m.ShowSession.business_date).where(
        m.ShowSession.program_id == program_id, m.ShowSession.publish_status == "published"), business_date)
    return {"date": business_date, "items": items, "nearest_known_dates": dates,
            "availability": "listed" if items else gaps.get(program_id) or (
                "no_sessions_in_window" if views[program_id] else "no_sessions_for_date")}


def sessions_at_place(session: Session, place_id: str, business_date: date,
                      window_start: str | None = None, window_end: str | None = None) -> dict[str, Any]:
    descendants = select(m.Place.place_id).where(m.Place.place_id == place_id).cte("session_places", recursive=True)
    descendants = descendants.union(select(m.Place.place_id).join(
        descendants, m.Place.parent_place_id == descendants.c.place_id))
    places = set(session.scalars(select(descendants.c.place_id)))
    members = session.execute(select(m.CatalogItem.item_id, m.CatalogItem.title, m.Program.program_id, m.Program.place_id)
        .join(m.Program, m.Program.program_id == m.CatalogItem.program_id)
        .where(m.Program.publish_status == "published", m.CatalogItem.publish_status == "published",
               or_(m.Program.place_id.in_(places), m.Program.program_id.in_(select(m.ShowSession.program_id).where(
                   m.ShowSession.stage_place_id.in_(places))), m.Program.program_id.in_(select(m.RegularShowSession.program_id).where(
                   m.RegularShowSession.stage_place_id.in_(places)))))).all()
    views, gaps = session_rows(session, {member.program_id for member in members}, business_date)
    counts = dict.fromkeys(SHOW_WINDOWS, 0)
    items, has_sessions = [], False
    for item_id, title, program_id, venue in members:
        rows = [row for row in views[program_id] if (venue in places or row["stage_place_id"] in places)
                and row["starts_at"]]
        has_sessions |= bool(rows)
        rows = [row for row in rows if in_clock_window(row, window_start, window_end)]
        if rows:
            clocks = [row["starts_at"].strftime("%H:%M") for row in rows]
            for clock in clocks:
                period = next(period for period, (start, end) in SHOW_WINDOWS.items() if start <= clock < end)
                counts[period] += 1
            basis = rows[0]["schedule_basis"]
            items.append({"item_id": item_id, "title": title, "starts": clocks, "ends_known": all(row["ends_at"] for row in rows),
                          "schedule_basis": basis, **({"schedule_note": SHOW_NOTE} if basis == "regular" else {})})
    items.sort(key=lambda row: (row["starts"][0], row["item_id"]))
    dates = [] if items else nearest_dates(session, select(m.ShowSession.business_date).where(
        m.ShowSession.publish_status == "published", m.ShowSession.program_id.in_({member.program_id for member in members}),
        or_(m.ShowSession.program_id.in_({member.program_id for member in members if member.place_id in places}),
            m.ShowSession.stage_place_id.in_(places))), business_date)
    truncated = len(items) > 25
    return {"date": business_date, "items": items[:25], "total_sessions": sum(counts.values()), "period_counts": counts,
            "truncated": truncated, **({"hint": "请用 window_start / window_end 缩小时段"} if truncated else {}),
            "availability": "listed" if items else ("no_sessions_in_window" if has_sessions else "no_sessions_for_date"),
            **({"schedule_gaps": gaps} if gaps else {}), "nearest_known_dates": dates}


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


def dated_program_sessions(session: Session, program_ids: list[str], business_date: date) -> dict:
    if not program_ids:
        return {}
    views, _ = session_rows(session, program_ids, business_date)
    rows = [row for group in views.values() for row in group if row["business_status"] not in ("closed", "cancelled", "superseded")]
    durations = ShowDurations(load_show_duration_facts(session)) if any(row["ends_at"] is None for row in rows) else None
    dated = defaultdict(list)
    for row in rows:
        estimate = None
        if row["ends_at"] is None and durations:
            program = durations.facts.rows["program"][row["program_id"]]
            raw = {**row, **{key: instant.isoformat() if (instant := row[key]) else None
                             for key in ("starts_at", "ends_at", "admission_deadline")}}
            estimate = durations.for_session(program, raw, business_date)
        brief = {field: row[field] for field in ("session_id", "starts_at", "ends_at", "stage_name", "schedule_basis")}
        if row.get("schedule_note"):
            brief["schedule_note"] = row["schedule_note"]
        dated[row["program_id"]].append({**brief, "business_date": business_date,
                                         "estimated_minutes": estimate["minutes"] if estimate else None})
    return dated


def park_catalog_link(session: Session, place_id: str | None) -> dict | None:
    if place_id is None:
        return None
    ancestors = select(m.Place.place_id, m.Place.parent_place_id).where(
        m.Place.place_id == place_id).cte("program_ancestors", recursive=True)
    ancestors = ancestors.union(select(m.Place.place_id, m.Place.parent_place_id).join(
        ancestors, m.Place.place_id == ancestors.c.parent_place_id))
    row = session.execute(select(m.CatalogItem.item_id, m.CatalogItem.title)
                          .join(ancestors, ancestors.c.place_id == m.CatalogItem.place_id)
                          .join(m.Place, m.Place.place_id == m.CatalogItem.place_id)
                          .where(m.Place.publish_status == "published", m.CatalogItem.publish_status == "published")
                          .order_by((ancestors.c.place_id == place_id).asc(), m.CatalogItem.item_id).limit(1)).mappings().first()
    return dict(row) if row else None


def place_detail(session: Session, place: m.Place, business_date: date, *, include_program_sessions: bool) -> dict[str, Any]:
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
    locations = m.Program.place_id.in_(select(descendants.c.place_id))
    if include_program_sessions:
        programs = session.execute(published_programs().where(locations).distinct(m.Program.program_id)
                                   .order_by(m.Program.program_id, m.CatalogItem.item_id)).all()
        programs = sorted(programs, key=lambda pair: (pair[0].name, pair[0].program_id))
        dated = dated_program_sessions(session, [program.program_id for program, _ in programs], business_date)
    else:
        programs = [(program, None) for program in session.scalars(select(m.Program).where(
            locations, m.Program.publish_status == "published").order_by(m.Program.name, m.Program.program_id))]
        dated = {}
    sources = evidence_map(session, [place, *(program for program, _ in programs),
                                     *(row for rows in related.values() for row in rows)])
    return {**fact_view(place, sources),
            **{key: [fact_view(row, sources) for row in rows] for key, rows in related.items()},
            "programs": [{**{key: getattr(program, key) for key in (
                "program_id", "place_id", "name", "stage_name", "schedule_text"
            )}, **fact_ref(program, sources),
                **({"item_id": item_id, "sessions": dated.get(program.program_id, [])} if item_id else {})}
                         for program, item_id in programs],
            "opening": opening_for_date(session, place, business_date)}


def get_catalog_stages(session: Session, item_id: str) -> dict[str, Any] | None:
    place_id = session.scalar(select(m.Place.place_id)
        .join(m.CatalogItem, m.CatalogItem.place_id == m.Place.place_id)
        .where(m.CatalogItem.item_id == item_id, m.CatalogItem.item_type == "place",
               m.CatalogItem.publish_status == "published", m.Place.publish_status == "published"))
    if place_id is None:
        return None

    descendants = select(m.Place.place_id).where(m.Place.place_id == place_id).cte("descendants", recursive=True)
    descendants = descendants.union(select(m.Place.place_id).join(
        descendants, m.Place.parent_place_id == descendants.c.place_id
    ))
    programs = select(m.Program.program_id, m.Program.name).where(
        m.Program.place_id.in_(select(descendants.c.place_id)), m.Program.publish_status == "published"
    ).cte("stage_programs")
    catalog_link = (select(m.CatalogItem.item_id)
        .where(m.CatalogItem.program_id == programs.c.program_id, m.CatalogItem.publish_status == "published")
        .order_by(m.CatalogItem.item_id).limit(1).scalar_subquery())
    sightings = _stage_program_sightings(programs)
    query = (select(m.Place.place_id, m.Place.name, programs.c.program_id, programs.c.name,
                    catalog_link, sightings.c.seen_on, sightings.c.basis)
        .join_from(sightings, m.Place, m.Place.place_id == sightings.c.stage_place_id)
        .join(programs, programs.c.program_id == sightings.c.program_id)
        .where(m.Place.publish_status == "published")
        .order_by(m.Place.name, m.Place.place_id, programs.c.name, programs.c.program_id))

    stages = {}
    for stage_id, stage_name, program_id, name, link, seen_on, basis in session.execute(query):
        stage = stages.setdefault(stage_id, {"stage_place_id": stage_id, "stage_name": stage_name, "programs": []})
        stage["programs"].append({"program_id": program_id, "name": name, "item_id": link,
                                  "seen_on": seen_on, "basis": basis})
    return {"place_id": place_id, "stages": list(stages.values())}


def _stage_program_sightings(programs):
    dated = (select(m.ShowSession.stage_place_id, m.ShowSession.program_id,
                    m.ShowSession.business_date.label("seen_on"), literal("dated").label("basis"))
        .join(programs, programs.c.program_id == m.ShowSession.program_id)
        .where(m.ShowSession.publish_status == "published", m.ShowSession.stage_place_id.is_not(None),
               m.ShowSession.business_status.not_in(("closed", "cancelled", "superseded"))))
    regular = (select(m.RegularShowSession.stage_place_id, m.RegularShowSession.program_id,
                      cast(func.timezone(SHANGHAI.key, m.RegularShowSession.observed_at), Date), literal("regular"))
        .join(programs, programs.c.program_id == m.RegularShowSession.program_id)
        .where(m.RegularShowSession.publish_status == "published", m.RegularShowSession.stage_place_id.is_not(None)))
    records = dated.union_all(regular).subquery()
    return (select(records)
        .distinct(records.c.stage_place_id, records.c.program_id)
        .order_by(records.c.stage_place_id, records.c.program_id, records.c.seen_on.desc().nulls_last(), records.c.basis)
        .subquery())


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
             **({"address": place.address if place and place.publish_status == "published" else None, "price_band_text": vendor.price_band_text,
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


def program_ticket_inclusions(session: Session, program_id: str, business_date: date) -> list[dict[str, Any]]:
    start = datetime.combine(business_date, time.min, SHANGHAI)
    tomorrow = start + timedelta(days=1)
    tp = m.TicketProduct
    valid_ticket = (
        tp.ticket_product_id.is_not(None)
        & (tp.publish_status == "published")
        & tp.planning_status.in_(("reference", "display_only"))
        & tp.is_demo.is_(False)
        & tp.business_status.not_in(("closed", "superseded", "cancelled"))
        & or_(tp.effective_from.is_(None), tp.effective_from < tomorrow)
        & or_(tp.effective_to.is_(None), tp.effective_to > start)
    )
    rows = session.execute(
        select(m.ProgramTicketInclusion, tp.name)
        .outerjoin(tp, tp.ticket_product_id == m.ProgramTicketInclusion.ticket_product_id)
        .where(
            m.ProgramTicketInclusion.program_id == program_id,
            m.ProgramTicketInclusion.publish_status == "published",
            m.ProgramTicketInclusion.planning_status.in_(("reference", "display_only")),
            m.ProgramTicketInclusion.is_demo.is_(False),
            m.ProgramTicketInclusion.business_status.not_in(("closed", "superseded", "cancelled")),
            or_(m.ProgramTicketInclusion.effective_from.is_(None), m.ProgramTicketInclusion.effective_from < tomorrow),
            or_(m.ProgramTicketInclusion.effective_to.is_(None), m.ProgramTicketInclusion.effective_to >= start),
            or_(m.ProgramTicketInclusion.ticket_product_id.is_(None), valid_ticket),
        )
        .order_by(m.ProgramTicketInclusion.ticket_product_id.is_not(None), m.ProgramTicketInclusion.inclusion_id)
    ).all()
    if not rows:
        return []
    ids = [row.inclusion_id for row, _ in rows]
    ev, src = m.FactEvidence, m.Source
    valid_sources: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for object_id, source in session.execute(
        select(ev.object_id, src)
        .join(src, src.source_id == ev.source_id)
        .where(
            ev.object_type == "program_ticket_inclusion",
            ev.object_id.in_(ids),
            ev.publish_status == "published",
            src.publish_status == "published",
            src.planning_status == "reference",
            src.is_demo.is_(False),
            src.business_status.not_in(("closed", "superseded", "cancelled")),
            or_(src.effective_from.is_(None), src.effective_from < tomorrow),
            or_(src.effective_to.is_(None), src.effective_to >= start),
        )
        .order_by(src.source_id)
    ):
        if (object_id, source.source_id) in seen:
            continue
        seen.add((object_id, source.source_id))
        valid_sources[object_id].append({k: getattr(source, k) for k in ("source_id", "name", "source_type", "url")})
    result = []
    for row, ticket_name in rows:
        linked = valid_sources.get(row.inclusion_id)
        if not linked:
            continue
        result.append({
            "inclusion_id": row.inclusion_id,
            "inclusion_status": row.inclusion_status,
            "ticket_product_id": row.ticket_product_id,
            "ticket_product_name": ticket_name,
            "evidence_note": row.evidence_note,
            "status": {key: getattr(row, key) for key in STATUS_FIELDS},
            "sources": linked,
        })
    return result


def dated_ticket_notes(day: date):
    start = datetime.combine(day, time.min, SHANGHAI)
    tomorrow = start + timedelta(days=1)
    rule, evidence, source = m.PriceRule, m.FactEvidence, m.Source
    has_source = exists(select(source.source_id).join(evidence, evidence.source_id == source.source_id).where(
        evidence.object_type == "price_rule", evidence.object_id == rule.price_rule_id,
        evidence.publish_status == "published", source.publish_status == "published",
        source.planning_status == "reference", source.is_demo.is_(False),
        source.business_status.not_in(("closed", "superseded", "cancelled")),
        or_(source.effective_from.is_(None), source.effective_from < tomorrow),
        or_(source.effective_to.is_(None), source.effective_to >= start),
    ))
    # Only individually dated offers belong beside the selected date. Regular tariffs use price_band_text.
    return select(func.array_agg(aggregate_order_by(rule.raw_text, rule.price_rule_id))).where(
        rule.object_type == m.CatalogItem.item_type, rule.object_type.in_(("place", "program")),
        rule.object_id == func.coalesce(m.CatalogItem.place_id, m.CatalogItem.program_id),
        rule.publish_status == "published",
        rule.planning_status.in_(("reference", "display_only")), rule.is_demo.is_(False),
        rule.business_status.not_in(("closed", "superseded", "cancelled")),
        rule.effective_from >= start, rule.effective_from < tomorrow,
        rule.effective_to >= start, rule.effective_to < tomorrow, rule.raw_text.is_not(None), has_source,
    ).correlate(m.CatalogItem).scalar_subquery()


def get_catalog_item(session: Session, item_id: str, business_date: date, *,
                     include_program_sessions: bool = False) -> dict[str, Any] | None:
    row = session.execute(select(m.CatalogItem, dated_ticket_notes(business_date), m.Place)
        .outerjoin(m.Place, m.Place.place_id == m.CatalogItem.place_id).where(
        m.CatalogItem.item_id == item_id, m.CatalogItem.publish_status == "published")).one_or_none()
    if row is None:
        return None
    item, ticket_notes, place = row
    fact = place if item.item_type == "place" else session.get(TARGETS[item.item_type], getattr(item, f"{item.item_type}_id"))
    if fact is None or fact.publish_status != "published":
        return None
    if item.item_type == "place":
        detail = place_detail(session, fact, business_date, include_program_sessions=include_program_sessions)
    else:
        place = session.get(m.Place, fact.place_id) if getattr(fact, "place_id", None) else None
        sources = evidence_map(session, [fact, place])
        detail = fact_view(fact, sources)
        if item.item_type == "program":
            detail.update(
                place=place_ref(place, sources),
                sessions=sessions_for_date(session, fact.program_id, business_date),
                ticket_inclusions=program_ticket_inclusions(session, fact.program_id, business_date),
            )
            if include_program_sessions:
                detail["park"] = park_catalog_link(session, fact.place_id)
        elif item.item_type == "food":
            detail["supplies"] = food_supplies(session, fact.food_id, business_date)
        else:
            detail.update(place=place_ref(place, sources), foods=vendor_foods(session, fact.vendor_id),
                          opening=opening_for_date(session, place, business_date) if place else None)
    if item.item_type in ("program", "place"):
        detail["dated_ticket_notes"] = list(dict.fromkeys(note for note in ticket_notes or [] if note.strip()))
    return {**catalog_fields(item), **detail, "media": item.media}
