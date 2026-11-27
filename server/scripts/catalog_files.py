"""Shared file and read-only catalog helpers for the offline maintenance tools."""

import json
import re
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from bianliang.content.maintenance.imports import object_type_for_file, parse_file
from bianliang.content.maintenance.records import MODELS, canonical, identity, snapshot

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "data/v2-patches"
ROUTE_DIR = ROOT / "data/source-routes"
SHANGHAI = ZoneInfo("Asia/Shanghai")
FACT_LABELS = {"opening": "营业", "admission": "票价", "per_capita": "人均", "supply": "供应",
               "session": "场次", "regular_session": "常规场次", "coordinates": "坐标", "business_status": "营业状态"}
FACT_TYPES = {"opening_rule": "opening", "regular_opening_rule": "opening", "food_supply": "supply",
              "show_session": "session", "regular_show_session": "regular_session", "place_entrance": "coordinates"}
FIELD_FACTS = {"latitude": "coordinates", "longitude": "coordinates", "coordinate_system": "coordinates",
               "external_poi_id": "coordinates", "entrance_place_id": "coordinates",
               "business_hours_text": "opening", "schedule_text": "regular_session",
               "business_status": "business_status", "closure": "business_status"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value, *, compact_rows=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact_rows:
        parts = []
        for key, rows in value.items():
            encoded = ("[\n" + ",\n".join("    " + json.dumps(row, ensure_ascii=False, allow_nan=False)
                                           for row in rows) + "\n  ]") if isinstance(rows, list) and rows else json.dumps(rows, ensure_ascii=False)
            parts.append(f"  {json.dumps(key)}: {encoded}")
        content = "{\n" + ",\n".join(parts) + "\n}"
    else:
        content = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
    path.write_text(content + "\n", encoding="utf-8")


@contextmanager
def readonly(database):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", database) or database in {"bianliang_dev", "postgres"}:
        raise ValueError("请输入允许读取的本地资料库名称")
    engine = create_engine(f"postgresql+psycopg://bianliang@127.0.0.1:5433/{database}",
                           connect_args={"connect_timeout": 3, "options": "-c timezone=Asia/Shanghai"})
    try:
        with Session(engine) as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            yield session
    finally:
        engine.dispose()


def load_rows(session, kinds):
    return {kind: {identity(kind, row): row for row in map(snapshot, session.scalars(select(MODELS[kind])))}
            for kind in kinds}


def business_date(value):
    if isinstance(value, datetime):
        return value.astimezone(SHANGHAI).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return business_date(datetime.fromisoformat(value))
        except ValueError:
            return None
    return None


def public_url(value):
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.hostname in {"localhost", "127.0.0.1", "::1"} or "." not in parts.hostname
                or any(re.search(r"token|password|secret|api.?key|^key$|signature|credential", key, re.I)
                       for key, _ in parse_qsl(parts.query, keep_blank_values=True))):
            return None
        return parts._replace(netloc=parts.netloc.lower(), fragment="").geturl()
    except ValueError:
        return None


def unpack(kind, record):
    operation, revision = record.get("operation", "create"), record.get("base_revision")
    payload = record.get("payload", {key: value for key, value in record.items()
                                    if key not in {"operation", "base_revision"}})
    object_id = record.get("object_id") if "payload" in record else None
    return operation, revision, object_id or identity(kind, payload), payload


def bundle_records(directory):
    for path in sorted(directory.rglob("*.json")):
        if "raw" in path.relative_to(directory).parts or not (kind := object_type_for_file(path.name)):
            continue
        for _, record in parse_file(path.read_bytes(), kind):
            yield path, kind, unpack(kind, record)


def fact_targets(kind, row, rows, *, field=None, changed=None, place_vendors=None):
    kind = canonical(kind)

    def locations(place_id, fact):
        return {("place", place_id, fact), *(("vendor", vendor_id, fact)
                for vendor_id in (place_vendors or {}).get(place_id, ()))} if place_id else set()

    if kind in {"opening_rule", "regular_opening_rule"}:
        targets = locations(row.get("place_id"), "opening")
        if row.get("closed") or row.get("business_status") in {"closed", "suspended"}:
            targets |= locations(row.get("place_id"), "business_status")
        return targets
    if kind == "place_entrance":
        return locations(row.get("place_id"), "coordinates")
    if kind in {"show_session", "regular_show_session"}:
        return {("program", row["program_id"], FACT_TYPES[kind])} if row.get("program_id") else set()
    if kind == "food_supply":
        return {("food", row["food_id"], "supply")} if row.get("food_id") else set()
    if kind == "price_rule":
        target, object_id = canonical(row.get("object_type")), row.get("object_id")
        if target in {"show_session", "opening_rule", "regular_opening_rule"}:
            link = rows.get(target, {}).get(object_id, {})
            target, object_id = (("program", link.get("program_id")) if target == "show_session"
                                 else ("place", link.get("place_id")))
        if target == "ticket_product":
            result = set()
            for link in rows.get("ticket_coverage", {}).values():
                if link.get("ticket_product_id") != object_id or link.get("publish_status", "published") != "published":
                    continue
                result |= fact_targets("price_rule", {"object_type": link["covered_type"],
                                                      "object_id": link["covered_id"]}, rows)
            return result
        if object_id and target in {"place", "program", "vendor"}:
            return {(target, object_id, "per_capita" if target == "vendor" else "admission")}
        return set()
    if kind not in {"place", "vendor", "program"}:
        return set()
    fields = {field} if field is not None else set(changed or ())
    selected = {FIELD_FACTS[key] for key in fields if key in FIELD_FACTS
                and (row.get(key) not in (None, "", "unknown", "UNKNOWN") or key == "closure")}
    band = row.get("price_band_text") or ""
    if "price_band_text" in fields and re.search(r"免费|[¥￥]\s*\d|\d\s*元", band) and not re.search(r"^(未|暂无|未知)", band):
        selected.add("per_capita" if kind == "vendor" else "admission")
    if kind == "place":
        return set().union(*(locations(row.get("place_id"), fact) for fact in selected))
    return {(kind, object_id, fact) for fact in selected if (object_id := row.get(kind + "_id"))}


def vendor_locations(rows):
    result = defaultdict(list)
    for key, row in rows.get("vendor", {}).items():
        if row.get("place_id"):
            result[row["place_id"]].append(key)
    return result
