from copy import deepcopy
from datetime import date, time
from decimal import Decimal
from functools import lru_cache
import json
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, ConfigDict, Field, StrictBool, StrictInt, StrictStr, create_model
from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Text, Time, select
from sqlalchemy.dialects.postgresql import ARRAY

from bianliang.content import models as m

MODELS = {
    "place": m.Place, "program": m.Program, "show_session": m.ShowSession, "opening_rule": m.OpeningRule,
    "regular_show_session": m.RegularShowSession,
    "regular_opening_rule": m.RegularOpeningRule,
    "food": m.Food, "vendor": m.Vendor, "food_supply": m.FoodSupply, "price_rule": m.PriceRule,
    "ticket_product": m.TicketProduct, "ticket_coverage": m.TicketCoverage,
    "program_ticket_inclusion": m.ProgramTicketInclusion, "place_entrance": m.PlaceEntrance,
    "catalog_item": m.CatalogItem, "source": m.Source, "fact_evidence": m.FactEvidence,
}
REFERENCE_MODELS = {**MODELS, "facility": m.PlaceFacility}
ALIASES = {"session": "show_session", "open_rule": "opening_rule", "supply": "food_supply",
           "entrance": "place_entrance", "catalog": "catalog_item", "evidence": "fact_evidence"}
MANAGED = {"revision", "publish_status", "created_at", "updated_at"}
PUBLICATION_LOCK = 1135987788
ENUMS = {
    "coordinate_system": Literal["gcj02", "wgs84", "unknown"],
    "publish_status": Literal["published"],
    "spiciness": Literal["none", "mild", "hot"],
    "item_type": Literal["place", "program", "food", "vendor"],
    "covered_type": Literal["place", "program", "session"],
    "inclusion_status": Literal["included_in_park_ticket", "separate_ticket"],
    "validity_days": Annotated[int, Field(strict=True, ge=1)],
    "segment": Annotated[int, Field(strict=True, ge=1, le=2147483647)],
    "meal_periods": list[Literal["breakfast", "lunch", "dinner", "late_night"]],
}


def canonical(kind):
    return ALIASES.get(kind, kind)


def json_value(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return deepcopy(value)


def snapshot(row):
    return {column.key: json_value(getattr(row, column.key)) for column in row.__table__.columns}


def effective_payload(change, current):
    if change.operation == "update" and current is not None:
        return {**{field: value for field, value in current.items() if field not in MANAGED}, **change.payload}
    return change.payload


def record_diff(before, after):
    before = before or {}
    return {field: {"before": before.get(field), "after": after.get(field)}
            for field in sorted((set(before) | set(after)) - MANAGED) if before.get(field) != after.get(field)}


def identity(kind, payload):
    columns = MODELS[kind].__table__.primary_key.columns
    values = [payload.get(column.key) for column in columns]
    if any(value is None for value in values):
        return None
    return str(values[0]) if len(values) == 1 else json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def get_record(session, kind, object_id, *, lock=False):
    model = REFERENCE_MODELS[kind]
    keys = list(model.__table__.primary_key.columns)
    try:
        values = json.loads(object_id) if len(keys) > 1 else [object_id]
        if not isinstance(values, list) or len(values) != len(keys):
            return None
        values = [int(value) if isinstance(key.type, Integer) else value for key, value in zip(keys, values)]
    except (ValueError, TypeError):
        return None
    statement = select(model).where(*(key == value for key, value in zip(keys, values)))
    if lock:
        statement = statement.with_for_update()
    return session.scalar(statement.execution_options(populate_existing=True))


def column_type(column):
    if column.key in ENUMS:
        return ENUMS[column.key]
    if isinstance(column.type, ARRAY):
        return list[StrictInt] if isinstance(column.type.item_type, Integer) else list[StrictStr]
    if isinstance(column.type, Boolean):
        return StrictBool
    if isinstance(column.type, Integer):
        return StrictInt
    if isinstance(column.type, Numeric):
        return Annotated[float, Field(strict=True, allow_inf_nan=False)]
    if isinstance(column.type, DateTime):
        return AwareDatetime
    if isinstance(column.type, Date):
        return date
    if isinstance(column.type, Time):
        return time
    if isinstance(column.type, Text):
        return StrictStr
    return dict[str, Any] if column.key != "media" else list[dict[str, Any]]


@lru_cache
def record_schema(kind):
    fields = {}
    for column in MODELS[kind].__table__.columns:
        annotation = column_type(column)
        if column.nullable:
            annotation, default = annotation | None, None
        elif column.key in ("created_at", "updated_at"):
            annotation, default = annotation | None, None
        elif column.default is not None and column.default.is_scalar:
            default = column.default.arg
        elif isinstance(column.type, ARRAY) or column.key == "media":
            default = []
        elif column.key == "unresolved_refs":
            default = {}
        else:
            default = ...
        fields[column.key] = (annotation, default)
    fields["source_ids"] = (list[StrictStr], [])
    return create_model(kind + "Record", __config__=ConfigDict(extra="forbid"), **fields)


def values_for_write(kind, payload):
    values = record_schema(kind).model_validate(payload).model_dump(exclude={"source_ids", *MANAGED})
    return values


def historical_revision(session, kind, object_id, revision):
    kind = canonical(kind)
    aliases = [alias for alias in ALIASES if canonical(alias) == kind]
    rows = session.scalars(select(m.ContentRevision).where(
        m.ContentRevision.object_type.in_([kind, *aliases]), m.ContentRevision.object_id == object_id,
    ).order_by(m.ContentRevision.revision))
    for row in rows:
        if row.revision == revision:
            return deepcopy(row.snapshot)
        if row.before_snapshot and row.before_snapshot.get("revision") == revision:
            return deepcopy(row.before_snapshot)
    current = get_record(session, kind, object_id)
    return snapshot(current) if current is not None and current.revision == revision else None
