from collections import defaultdict
from datetime import date, datetime, time
from functools import cached_property
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.content.opening import REGULAR_KIND, effective_opening_rules

TABLES = {
    "place": (m.Place, "place_id"), "program": (m.Program, "program_id"),
    "facility": (m.PlaceFacility, "facility_id"),
    "session": (m.ShowSession, "session_id"), "food": (m.Food, "food_id"),
    "vendor": (m.Vendor, "vendor_id"), "supply": (m.FoodSupply, "supply_id"),
    "opening_rule": (m.OpeningRule, "rule_id"), "catalog": (m.CatalogItem, "item_id"),
    "regular_show_session": (m.RegularShowSession, "regular_rule_id"),
    REGULAR_KIND: (m.RegularOpeningRule, "regular_rule_id"),
    "source": (m.Source, "source_id"), "evidence": (m.FactEvidence, "evidence_id"),
    "price_rule": (m.PriceRule, "price_rule_id"), "ticket_product": (m.TicketProduct, "ticket_product_id"),
    "program_ticket_inclusion": (m.ProgramTicketInclusion, "inclusion_id"),
}


def json_value(value):
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def load_facts(session: Session) -> dict:
    # No provider or solver runs in this read transaction.
    result = {
        kind: {str(getattr(row, identity)): {column.key: json_value(getattr(row, column.key))
                                          for column in model.__table__.columns}
               for row in session.scalars(select(model))}
        for kind, (model, identity) in TABLES.items()
    }
    if not result["regular_show_session"]:
        del result["regular_show_session"]
    if not result["program_ticket_inclusion"]:
        del result["program_ticket_inclusion"]
    result["ticket_coverage"] = {f"{row.ticket_product_id}:{row.covered_type}:{row.covered_id}":
                                 {column.key: json_value(getattr(row, column.key)) for column in m.TicketCoverage.__table__.columns}
                                 for row in session.scalars(select(m.TicketCoverage))}
    return result


class Facts:
    def __init__(self, rows: dict):
        self.rows = rows
        self.used: dict[str, dict] = {}
        self._indexes = {}

    def get(self, kind, identity):
        row = self.rows.get(kind, {}).get(str(identity))
        if row is not None:
            self.used.setdefault(kind, {})[str(identity)] = row
        return row

    def find(self, kind, **filters):
        fields = tuple(filters)
        values = tuple(filters.values())
        rows = self.rows.get(kind, {})
        try:
            hash(values)
        except TypeError:
            return [self.get(kind, identity) for identity, row in rows.items()
                    if all(row.get(field) == value for field, value in filters.items())]
        key = (kind, fields)
        if key not in self._indexes:
            index = defaultdict(list)
            for identity, row in rows.items():
                row_values = tuple(row.get(field) for field in fields)
                try:
                    index[row_values].append(identity)
                except TypeError:
                    # JSON arrays and objects can only match through the scan above.
                    continue
            self._indexes[key] = index
        return [self.get(kind, identity) for identity in self._indexes[key].get(values, ())]

    def diet_labels(self, food_id):
        return (self.get("food", food_id) or {}).get("diet_labels")

    @cached_property
    def price_rules_by_target(self):
        targets = defaultdict(list)
        for identity, row in self.rows.get("price_rule", {}).items():
            targets[row.get("object_type"), row.get("object_id")].append(identity)
        return targets

    @cached_property
    def program_inclusions_by_program(self):
        targets = defaultdict(list)
        for identity, row in self.rows.get("program_ticket_inclusion", {}).items():
            targets[row.get("program_id")].append(identity)
        return targets

    def reference(self, kind, identity):
        row = self.get(kind, identity)
        if not reference_eligible(row):
            return []
        result = [{"object_type": kind, "object_id": str(identity), "revision": row.get("revision"),
                   "planning_status": row.get("planning_status"), "validation_status": row.get("validation_status")}]
        legacy_kinds = {"session": "show_session", "opening_rule": "open_rule"}
        for evidence in self.find("evidence", object_id=str(identity)):
            aliases = {"supply": "food_supply"}
            if evidence["object_type"] not in (kind, legacy_kinds.get(kind), aliases.get(kind)) or not usable(evidence):
                continue
            source = self.get("source", evidence["source_id"])
            if source is not None and not reference_eligible(source):
                continue
            result.append({"source_id": evidence["source_id"], "revision": source["revision"] if source else None,
                           "field": evidence["field"], "note": evidence["note"]})
        return result

    def opening(self, place_id, day):
        return effective_opening_rules(place_id, day, self.rows.get("opening_rule", {}).values(),
                                       self.rows.get(REGULAR_KIND, {}).values())

    def opening_references(self, rule):
        return [ref for identity in rule["rule_ids"] for ref in self.reference(opening_kind(rule), identity)]


def opening_kind(rule):
    return REGULAR_KIND if rule["basis"] == "regular" else "opening_rule"


def reference_eligible(row):
    return row is not None and row.get("planning_status", "reference") == "reference"


def usable(row):
    return (reference_eligible(row) and row.get("publish_status", "published") == "published"
            and not row.get("is_demo", False) and row.get("business_status") not in {"cancelled", "closed", "superseded"})
