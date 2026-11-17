"""Read-only legacy extraction, followed by an optional atomic PostgreSQL import."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, Date, DateTime, func, or_, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.db import SessionLocal
from bianliang.planner.meals import MEAL_PERIODS

SHANGHAI = ZoneInfo("Asia/Shanghai")
MODELS = {
    "source": m.Source,
    "place": m.Place,
    "entrance": m.PlaceEntrance,
    "highlight": m.PlaceHighlight,
    "facility": m.PlaceFacility,
    "program": m.Program,
    "show_session": m.ShowSession,
    "food": m.Food,
    "vendor": m.Vendor,
    "supply": m.FoodSupply,
    "open_rule": m.OpeningRule,
}
RENAMED = {
    "business_hours_text": "business_hours",
    "price_band_text": "price_band",
}
DEFAULTS = {
    "coordinate_system": "unknown",
    "reentry": "unknown",
    "reservation": "unknown",
    "is_demo": False,
    "publish_status": "published",
}
MEAL_PERIOD_ALIASES = {"早餐": "breakfast", "午餐": "lunch", "晚餐": "dinner", "夜宵": "late_night"}
REFERENCES = {
    "place": {"parent_place_id": "place", "superseded_by": "place"},
    "entrance": {"place_id": "place", "entrance_place_id": "place"},
    "highlight": {"place_id": "place"},
    "facility": {"place_id": "place"},
    "program": {"place_id": "place"},
    "show_session": {"program_id": "program", "stage_place_id": "place"},
    "vendor": {"place_id": "place"},
    "supply": {"food_id": "food", "vendor_id": "vendor"},
    "open_rule": {"place_id": "place"},
}
MEDIA_FIELDS = {
    "media_id": "mediaId", "caption": "title", "description": "description", "source": "source",
    "source_page_url": "sourcePageUrl", "publisher": "publisher", "author": "author",
    "rights_status": "rightsStatus", "publication_status": "publicationStatus",
    "validation_status": "validationStatus", "usage_scope": "usageScope", "notes": "notes",
}
TITLE_TRANSLATION = str.maketrans({
    **{chr(code): chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)},
    "\u3000": " ", "《": "", "》": "",
})


def nullable(value: Any) -> Any:
    if value is None or (isinstance(value, str) and value.strip() in ("", "None", "null")):
        return None
    return value


def normalize_meal_periods(values: list[str]) -> tuple[list[str], list[str]]:
    periods, raw = [], []
    for value in values:
        normalized = MEAL_PERIOD_ALIASES.get(value, value)
        if normalized in MEAL_PERIODS:
            periods.append(normalized)
        else:
            raw.append(value)
    return periods, raw


def timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI)


@dataclass
class ImportPlan:
    rows: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    place_links: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    revisions: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=lambda: {
        "counts": {},
        "unresolved_refs": {"total": 0, "by_kind": {}, "items": []},
        "missing_sources": {"total": 0, "items": []},
        "catalog": {"generated": 0, "superseded_excluded": 0, "unmatched_bindings": []},
        "possible_duplicates": [],
        "unmapped_meal_periods": {},
        "media": {"read": 0, "attached": 0, "unattached": 0, "issues": [], "missing_indexes": []},
        "revisions": {"current": 0, "historical": 0, "duplicates": 0, "imported": 0},
        "not_imported": [],
    })

    def count(self, kind: str) -> dict[str, Any]:
        return self.report["counts"].setdefault(
            kind, {"read": 0, "imported": 0, "skipped": 0, "reasons": {}, "skipped_items": []}
        )

    def skip(self, kind: str, object_id: str, reason: str) -> None:
        count = self.count(kind)
        count["skipped"] += 1
        count["reasons"][reason] = count["reasons"].get(reason, 0) + 1
        count["skipped_items"].append({"id": object_id, "reason": reason})

    def unresolved(self, kind: str, object_id: str, key: str, value: Any) -> None:
        report = self.report["unresolved_refs"]
        report["total"] += 1
        report["by_kind"][kind] = report["by_kind"].get(kind, 0) + 1
        report["items"].append({"kind": kind, "id": object_id, "field": key, "value": value})


def map_record(kind: str, old: sqlite3.Row) -> dict[str, Any]:
    record = json.loads(old["record_json"])
    table = MODELS[kind].__table__
    primary_key = next(iter(table.primary_key.columns)).name
    row: dict[str, Any] = {}
    for column in table.columns:
        key = column.name
        if key in (primary_key, "legacy_kind", "legacy_id", "revision", "unresolved_refs"):
            continue
        value = nullable(record.get(key, record.get(RENAMED.get(key))))
        if value is None:
            if isinstance(column.type, ARRAY) or key == "media":
                value = []
            elif key in DEFAULTS:
                value = DEFAULTS[key]
            elif column.server_default is not None and key in ("created_at", "updated_at"):
                continue
        if value is not None:
            if isinstance(column.type, DateTime):
                value = timestamp(value)
            elif isinstance(column.type, Date):
                value = date.fromisoformat(value)
            elif isinstance(column.type, Boolean) and not isinstance(value, bool):
                raise ValueError(f"invalid_boolean:{key}")
        row[key] = value
    row.update({primary_key: old["id"], "legacy_kind": kind, "legacy_id": old["id"],
                "revision": old["version"], "unresolved_refs": {}})
    if kind == "place":
        original = record.get("coordinate_system")
        normalized = original.strip().lower() if isinstance(original, str) else None
        row["coordinate_system"] = normalized if normalized in ("gcj02", "wgs84") else "unknown"
        if original is not None and original != "unknown" and normalized not in ("gcj02", "wgs84"):
            row["unresolved_refs"]["coordinate_system"] = original
    if kind == "vendor":
        row["meal_periods"], row["meal_periods_raw"] = normalize_meal_periods(row["meal_periods"])
    return row


def resolve_references(
    plan: ImportPlan, kind: str, row: dict[str, Any], known: dict[str, set[str]]
) -> str | None:
    table = MODELS[kind].__table__
    for key, target in REFERENCES.get(kind, {}).items():
        value = row[key]
        if value is not None and value in known[target]:
            continue
        if not table.c[key].nullable:
            return f"missing_reference:{key}"
        if value is not None:
            row["unresolved_refs"][key] = value
            plan.unresolved(kind, row["legacy_id"], key, value)
        row[key] = None
    return None


def invalid_required(kind: str, row: dict[str, Any]) -> str | None:
    for column in MODELS[kind].__table__.columns:
        if not column.nullable and column.server_default is None and row.get(column.name) is None:
            return f"missing_required_field:{column.name}"
    return None


def collect_facts(plan: ImportPlan, old_rows: list[sqlite3.Row]) -> None:
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    known: dict[str, set[str]] = defaultdict(set)
    for old in old_rows:
        grouped[old["kind"]].append(old)
    for kind in (*MODELS, *(k for k in grouped if k not in MODELS)):
        plan.count(kind)["read"] = len(grouped[kind])
        if kind not in MODELS:
            for old in grouped[kind]:
                plan.skip(kind, old["id"], "unsupported_kind")
            continue
        for old in grouped[kind]:
            try:
                row = map_record(kind, old)
            except (ValueError, TypeError) as exc:
                plan.skip(kind, old["id"], f"invalid_record:{exc}")
                continue
            if kind == "vendor":
                unmapped = plan.report["unmapped_meal_periods"]
                for period in row["meal_periods_raw"]:
                    unmapped[period] = unmapped.get(period, 0) + 1
            for key, value in row["unresolved_refs"].items():
                plan.unresolved(kind, old["id"], key, value)
            reason = invalid_required(kind, row)
            if reason is None and kind != "place":
                reason = resolve_references(plan, kind, row, known)
            if reason:
                plan.skip(kind, old["id"], reason)
                continue
            plan.rows[kind].append(row)
            known[kind].add(old["id"])
            plan.count(kind)["imported"] += 1
    for row in plan.rows["place"]:
        resolve_references(plan, "place", row, known)
        plan.place_links.append({key: row[key] for key in ("place_id", "parent_place_id", "superseded_by")})


def collect_graphs(plan: ImportPlan, conn: sqlite3.Connection, bindings: list[sqlite3.Row]) -> None:
    names = {r["id"]: nullable(json.loads(r["content"]).get("name")) for r in conn.execute("SELECT * FROM scenic")}
    place_ids = {r["place_id"] for r in plan.rows["place"]}
    scenic_places = {r["object_id"]: r["fact_id"] for r in bindings if r["kind"] == "scenic" and r["fact_kind"] == "place"}
    for old in conn.execute("SELECT * FROM networks ORDER BY scenic_id"):
        graph_id = old["scenic_id"]
        place_id = scenic_places.get(graph_id)
        unresolved = {}
        if place_id is not None and place_id not in place_ids:
            unresolved["place_id"] = place_id
            plan.unresolved("route_graph", graph_id, "place_id", place_id)
            place_id = None
        plan.rows["route_graph"].append({
            "graph_id": graph_id, "place_id": place_id, "name": names.get(graph_id) or graph_id,
            "is_simulated": True, "geojson": json.loads(old["geojson"]),
            "planning_status": "candidate", "validation_status": "unverified", "is_demo": True,
            "rights_status": "internal_only", "business_status": "active", "legacy_kind": "network",
            "legacy_id": graph_id, "unresolved_refs": unresolved,
        })
        plan.count("route_graph")["read"] += 1
        plan.count("route_graph")["imported"] += 1


def collect_catalog(plan: ImportPlan, bindings: list[sqlite3.Row]) -> None:
    places = {r["place_id"]: r for r in plan.rows["place"]}
    for kind in ("place", "program", "food", "vendor"):
        for row in plan.rows[kind]:
            if kind == "place":
                if row["superseded_by"] or "superseded_by" in row["unresolved_refs"]:
                    plan.report["catalog"]["superseded_excluded"] += 1
                    continue
                if row["place_type"] not in ("scenic", "night_visit"):
                    continue
            object_id = row[f"{kind}_id"]
            place = places.get(row.get("place_id"), {})
            name = place.get("name") if kind == "vendor" else row["name"]
            description = row.get("description")
            plan.rows["catalog_item"].append({
                "item_id": f"{kind}:{object_id}", "item_type": kind,
                "place_id": object_id if kind == "place" else None,
                "program_id": object_id if kind == "program" else None,
                "food_id": object_id if kind == "food" else None,
                "vendor_id": object_id if kind == "vendor" else None,
                "title": name or object_id, "summary": description[:120] if description else None,
                "category": row.get("place_type") if kind == "place" else row.get("cuisine"),
                "media": [], "legacy_object_kind": None, "legacy_object_id": None,
            })
    items = {r["item_id"]: r for r in plan.rows["catalog_item"]}
    # Frontend bindings take the single legacy slot before provider POI bindings.
    ordered = sorted(bindings, key=lambda r: (r["kind"] not in ("scenic", "program", "food", "vendor"), r["kind"], r["object_id"]))
    for binding in ordered:
        item_id = f"{binding['fact_kind']}:{binding['fact_id']}"
        item = items.get(item_id)
        if item is None or item["legacy_object_id"] is not None:
            plan.report["catalog"]["unmatched_bindings"].append(dict(binding))
            continue
        item.update(legacy_object_kind=binding["kind"], legacy_object_id=binding["object_id"])
    plan.report["catalog"]["generated"] = len(items)
    plan.report["catalog"]["by_type"] = dict(Counter(r["item_type"] for r in items.values()))


def collect_possible_duplicates(plan: ImportPlan, old_rows: list[sqlite3.Row]) -> None:
    facts = {f"{kind}:{row['legacy_id']}": row for kind in ("place", "program", "food", "vendor")
             for row in plan.rows[kind]}
    sources = {f"{old['kind']}:{old['id']}": json.loads(old["record_json"]).get("source_ids") or []
               for old in old_rows}
    groups: dict[tuple[str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for item in plan.rows["catalog_item"]:
        item_id = item["item_id"]
        title = item["title"].translate(TITLE_TRANSLATION).strip()
        key = (item["item_type"], title, facts[item_id].get("place_id"))
        groups[key].append({"item_id": item_id, "source_ids": sorted(sources[item_id])})
    for (item_type, title, place_id), items in sorted(
        groups.items(), key=lambda entry: (entry[0][0], entry[0][1], entry[0][2] or "")
    ):
        if len(items) > 1:
            plan.report["possible_duplicates"].append({
                "item_type": item_type, "normalized_title": title, "place_id": place_id,
                "items": sorted(items, key=lambda item: item["item_id"]),
            })


def media_object_id(object_id: str | None, rows: dict[str, Any], prefix: str) -> str | None:
    if object_id in rows:
        return object_id
    if object_id and object_id.startswith(prefix) and not object_id.startswith(prefix + "wb_"):
        converted = prefix + "wb_" + object_id[len(prefix):]
        if converted in rows:
            return converted
    return None


def place_media_target(
    place_id: str, items: dict[str, Any], places: dict[str, Any], original_target: str
) -> tuple[dict[str, Any], dict[str, str]] | None:
    seen = set()
    current = place_id
    while current in places and current not in seen:
        seen.add(current)
        item = items.get(f"place:{current}")
        if item is not None:
            metadata = {} if current == place_id else {
                "attached_via": "parent_place", "original_target": original_target,
            }
            return item, metadata
        current = places[current]["parent_place_id"]
    return None


def media_target(
    record: dict[str, Any], items: dict[str, Any], places: dict[str, Any], highlights: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]] | None:
    target_table = nullable(record.get("targetTable"))
    original_id = nullable(record.get("placeId"))
    if target_table == "24_highlights":
        highlight_id = media_object_id(original_id, highlights, "hl_")
        return (highlights[highlight_id], {}) if highlight_id is not None else None
    if target_table == "10_places" or (target_table is None and original_id is not None):
        place_id = media_object_id(original_id, places, "pl_")
        if place_id is not None:
            return place_media_target(place_id, items, places, original_id)
        if target_table == "10_places":
            return None
    if target_table is not None:
        return None
    direct = {f"{kind}:{record[key]}" for kind, key in (
        ("program", "programId"), ("food", "foodId"), ("vendor", "vendorId")
    ) if record.get(key) and f"{kind}:{record[key]}" in items}
    if direct:
        return (items[next(iter(direct))], {}) if len(direct) == 1 else None
    scenic_id = nullable(record.get("scenicId"))
    matches = [key for key, row in items.items() if scenic_id is not None
               and row["legacy_object_kind"] == "scenic" and row["legacy_object_id"] == scenic_id]
    return (items[matches[0]], {}) if len(matches) == 1 else None


def media_item(record: dict[str, Any], kind: str, path: str) -> dict[str, Any]:
    media = {key: nullable(record.get(old_key)) for key, old_key in MEDIA_FIELDS.items()}
    media.update(kind=kind, path=path)
    if media["caption"] is None:
        media["caption"] = nullable(record.get("caption"))
    try:
        media["order"] = int(record.get("order"))
    except (ValueError, TypeError, OverflowError):
        media["order"] = None
    return media


def collect_media(plan: ImportPlan, directory: Path) -> None:
    items = {r["item_id"]: r for r in plan.rows["catalog_item"]}
    places = {r["place_id"]: r for r in plan.rows["place"]}
    highlights = {r["highlight_id"]: r for r in plan.rows["highlight"]}
    report = plan.report["media"]
    for filename, kind in (("scenicMedia.generated.json", "image"), ("scenicVideoAssets.generated.json", "video")):
        path = directory / filename
        if not path.is_file():
            report["missing_indexes"].append(filename)
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        records = document.get("records", [])
        for record in records:
            report["read"] += 1
            target = media_target(record, items, places, highlights)
            media_path = nullable(record.get("url")) or nullable(record.get("path"))
            if target is None or media_path is None:
                report["unattached"] += 1
                report["issues"].append({"file": filename, "media_id": record.get("mediaId"),
                                        "reason": "unmatched_target" if target is None else "missing_path"})
                continue
            row, metadata = target
            row["media"].append({**media_item(record, kind, media_path), **metadata})
            report["attached"] += 1
    for row in (*items.values(), *highlights.values()):
        row["media"].sort(key=lambda media: (
            media["order"] is None, media["order"] if media["order"] is not None else 0,
            media["media_id"] or "",
        ))


def collect_evidence(plan: ImportPlan, old_rows: list[sqlite3.Row]) -> None:
    source_ids = {r["source_id"] for r in plan.rows["source"]}
    imported = {(kind, r["legacy_id"]) for kind in MODELS for r in plan.rows[kind]}
    seen = set()
    for old in old_rows:
        kind, object_id = old["kind"], old["id"]
        if (kind, object_id) not in imported:
            continue
        for source_id in json.loads(old["record_json"]).get("source_ids", []) or []:
            key = (kind, object_id, source_id)
            if key in seen:
                continue
            seen.add(key)
            if source_id not in source_ids:
                missing = plan.report["missing_sources"]
                missing["total"] += 1
                missing["items"].append({"kind": kind, "id": object_id, "source_id": source_id})
                continue
            plan.evidence.append({"object_type": kind, "object_id": object_id,
                                  "source_id": source_id, "field": None, "note": None})
    plan.report["evidence_generated"] = len(plan.evidence)


def collect_revisions(plan: ImportPlan, old_rows: list[sqlite3.Row], conn: sqlite3.Connection) -> None:
    seen = set()
    report = plan.report["revisions"]
    historical = conn.execute("SELECT * FROM city_fact_revisions ORDER BY kind, id, version")
    for origin, rows, count_key in (("legacy_import", old_rows, "current"), ("legacy_revision", historical, "historical")):
        for old in rows:
            report[count_key] += 1
            if old["kind"] not in MODELS:
                continue
            key = (old["kind"], old["id"], old["version"])
            if key in seen:
                report["duplicates"] += 1
                continue
            seen.add(key)
            revision = {"object_type": key[0], "object_id": key[1], "revision": key[2],
                        "snapshot": json.loads(old["record_json"]), "origin": origin}
            if origin == "legacy_revision" and nullable(old["imported_at"]):
                revision["recorded_at"] = timestamp(old["imported_at"])
            plan.revisions.append(revision)
    report["imported"] = len(plan.revisions)


def build_plan(sqlite_path: Path, frontend_data: Path) -> ImportPlan:
    plan = ImportPlan()
    conn = sqlite3.connect(sqlite_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        old_rows = conn.execute("SELECT * FROM city_facts ORDER BY kind, id").fetchall()
        bindings = conn.execute("SELECT * FROM city_object_bindings ORDER BY kind, object_id").fetchall()
        collect_facts(plan, old_rows)
        collect_graphs(plan, conn, bindings)
        collect_catalog(plan, bindings)
        collect_possible_duplicates(plan, old_rows)
        collect_media(plan, frontend_data)
        collect_evidence(plan, old_rows)
        collect_revisions(plan, old_rows, conn)
        imported_tables = {"city_facts", "city_fact_revisions", "city_object_bindings", "scenic", "networks"}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in sorted(tables - imported_tables - {"sqlite_sequence"} | {"observations"}):
            reason = "simulated_crowd_not_imported" if table == "observations" else "outside_content_scope"
            plan.report["not_imported"].append({"table": table, "reason": reason})
        return plan
    finally:
        conn.close()


def upsert_rows(session: Session, model: type, rows: list[dict[str, Any]], immutable: bool = False) -> None:
    table = model.__table__
    for start in range(0, len(rows), 100):
        batch = rows[start:start + 100]
        # Optional timestamps differ across revisions; group inserts by their actual columns.
        groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for row in batch:
            groups[tuple(sorted(row))].append(row)
        for group in groups.values():
            statement = insert(table).values(group)
            if immutable:
                statement = statement.on_conflict_do_nothing()
            else:
                keys = next(iter(group)).keys()
                excluded = {"created_at", "updated_at"}
                if model is m.Place:
                    excluded.update(("parent_place_id", "superseded_by"))
                values = {key: statement.excluded[key] for key in keys
                          if key not in table.primary_key.columns and key not in excluded}
                changed = or_(*(table.c[key].is_distinct_from(value) for key, value in values.items()))
                if "updated_at" in table.c:
                    values["updated_at"] = func.now()
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns), set_=values, where=changed
                )
            session.execute(statement)


def apply_plan(session: Session, plan: ImportPlan) -> None:
    for kind, model in MODELS.items():
        rows = plan.rows[kind]
        if kind == "place":
            rows = [dict(row, parent_place_id=None, superseded_by=None) for row in rows]
        upsert_rows(session, model, rows)
        if kind == "place":
            for links in plan.place_links:
                session.execute(update(m.Place).where(m.Place.place_id == links["place_id"], or_(
                    m.Place.parent_place_id.is_distinct_from(links["parent_place_id"]),
                    m.Place.superseded_by.is_distinct_from(links["superseded_by"]),
                )).values(
                    parent_place_id=links["parent_place_id"], superseded_by=links["superseded_by"]
                ))
    upsert_rows(session, m.RouteGraph, plan.rows["route_graph"])
    upsert_rows(session, m.CatalogItem, plan.rows["catalog_item"])
    upsert_rows(session, m.FactEvidence, plan.evidence, immutable=True)
    upsert_rows(session, m.ContentRevision, plan.revisions, immutable=True)


def import_legacy(
    sqlite_path: Path, frontend_data: Path, *, apply: bool = False,
    session: Session | None = None, report_path: Path | None = None,
) -> dict[str, Any]:
    plan = build_plan(sqlite_path, frontend_data)
    if apply:
        if session is None:
            with SessionLocal.begin() as owned_session:
                apply_plan(owned_session, plan)
        else:
            with session.begin_nested():
                apply_plan(session, plan)
    plan.report["mode"] = "apply" if apply else "dry_run"
    if report_path is not None:
        report_path.write_text(json.dumps(plan.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan.report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", type=Path, default=Path("../data/tourism.sqlite3"))
    parser.add_argument("--frontend-data", type=Path, default=Path("../frontend/src/data"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = import_legacy(args.sqlite, args.frontend_data, apply=args.apply, report_path=args.report)
    print(f"mode: {report['mode']}")
    print(f"{'kind':<16} {'read':>8} {'imported':>8} {'skipped':>8}")
    for kind, count in report["counts"].items():
        print(f"{kind:<16} {count['read']:>8} {count['imported']:>8} {count['skipped']:>8}")
        for reason, count_value in count["reasons"].items():
            print(f"  {reason}: {count_value}")
    print(f"unresolved_refs: {report['unresolved_refs']['total']}; missing_sources: {report['missing_sources']['total']}")
    print(f"catalog: {report['catalog']['generated']}; media attached: {report['media']['attached']}; unattached: {report['media']['unattached']}")
    duplicates = Counter(group["item_type"] for group in report["possible_duplicates"])
    print(f"possible_duplicates: {len(report['possible_duplicates'])} groups; by_type: {dict(sorted(duplicates.items()))}")
    for item in report["not_imported"]:
        print(f"not imported: {item['table']} ({item['reason']})")


if __name__ == "__main__":
    main()
