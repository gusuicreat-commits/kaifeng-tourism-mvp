from datetime import datetime, time, timedelta

from bianliang.content.opening import SHANGHAI, effective_on, local_datetime
from bianliang.planning.facts import opening_kind, usable

EVIDENCE_KINDS = {"session": {"session", "show_session"}, "opening_rule": {"opening_rule", "open_rule"},
                  "supply": {"supply", "food_supply"}, "price_rule": {"price_rule"}}


def dated_minute(timestamp, day, *, closing=False):
    if timestamp is None:
        return None
    instant = local_datetime(timestamp)
    if closing and instant.date() == day + timedelta(days=1) and instant.time() == time(0):
        return 1440
    if instant.date() != day or instant.second or instant.microsecond:
        return None
    return instant.hour * 60 + instant.minute


def has_sources(facts, kind, object_id, day, *, fields=None):
    return any(evidence["object_type"] in EVIDENCE_KINDS.get(kind, {kind}) and usable(evidence)
               and (fields is None or evidence.get("field") in fields)
               and available_on(facts.get("source", evidence["source_id"]), day)
               for evidence in facts.find("evidence", object_id=str(object_id)))


def available_on(row, day):
    return usable(row) and effective_on(row, day)


def sourced_closure(facts, kind, identity, day):
    row = facts.get(kind, identity)
    return bool(row and (row.get("closed") or row.get("business_status") in {"closed", "cancelled"})
                and row.get("publish_status", "published") == "published"
                and row.get("planning_status", "reference") == "reference" and not row.get("is_demo")
                and effective_on(row, day) and has_sources(facts, kind, identity, day,
                    fields={"business_status", "closure"} if kind in {"place", "vendor"} else None))


def confirmed_closed(facts, rule, day):
    return rule["closed"] and any(sourced_closure(facts, opening_kind(rule), identity, day)
                                  for identity in rule["rule_ids"])


def opening_window(facts, rule, day):
    if rule["closed"] or not available_on(rule, day):
        return None
    if not all(has_sources(facts, opening_kind(rule), identity, day) for identity in rule["rule_ids"]):
        return None
    opens = dated_minute(rule["opens_at"], day)
    tomorrow = day + timedelta(days=1)
    close_at, last_at = rule["closes_at"], rule["last_entry_at"]
    closes = 1440 if close_at and close_at.date() == tomorrow else dated_minute(close_at, day)
    last = 1440 if last_at and close_at and last_at.date() == tomorrow and last_at <= close_at else dated_minute(last_at, day)
    if opens is None or closes is None or opens >= closes or (rule["last_entry_at"] is not None and last is None):
        return None
    return opens, closes, last


def session_start(facts, row, day):
    if not available_on(row, day) or row.get("business_date") != day.isoformat():
        return None
    if row.get("schedule_basis") == "regular":
        if not available_on(facts.get("source", row["source_id"]), day):
            return None
    elif not has_sources(facts, "session", row["session_id"], day):
        return None
    start = dated_minute(row["starts_at"], day)
    if start is None:
        return None
    deadline = row.get("admission_deadline")
    if deadline and (dated_minute(deadline, day) is None or datetime.fromisoformat(deadline) > datetime.fromisoformat(row["starts_at"])):
        return None
    return start


def session_window(facts, row, day, *, estimated_minutes=None):
    start = session_start(facts, row, day)
    if start is None:
        return None
    end = dated_minute(row["ends_at"], day, closing=True)
    if row["ends_at"] is None and estimated_minutes is not None:
        end = start + estimated_minutes
    return (start, end) if end is not None and start < end <= 1440 else None


def sourced_supply(facts, row, day):
    return (available_on(row, day) and has_sources(facts, "supply", row["supply_id"], day)
            and usable(facts.get("food", row["food_id"])))


def available_supply(facts, row, day):
    return usable(facts.get("vendor", row["vendor_id"])) and sourced_supply(facts, row, day)


def available_prices(facts, object_type, object_id, day):
    identities = facts.price_rules_by_target.get((object_type, object_id), ())
    return [row for row in (facts.get("price_rule", key) for key in identities)
            if available_on(row, day) and row.get("amount_minor") is not None and row.get("currency") and row.get("unit")
            and has_sources(facts, "price_rule", row["price_rule_id"], day)]


def available_program_inclusions(facts, program_id, day):
    identities = facts.program_inclusions_by_program.get(program_id, ())
    return [row for row in (facts.get("program_ticket_inclusion", key) for key in identities)
            if available_on(row, day) and has_sources(facts, "program_ticket_inclusion", row["inclusion_id"], day)]
