from collections import defaultdict
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bianliang.content.models import OpeningRule, RegularOpeningRule

SHANGHAI = ZoneInfo("Asia/Shanghai")
REGULAR_KIND = "regular_opening_rule"
REGULAR_NOTE = "按常规营业时间，出发前请再核实。未逐日核实。"


def local_datetime(value):
    if value is None:
        return None
    return (datetime.fromisoformat(value) if isinstance(value, str) else value).astimezone(SHANGHAI)


def effective_on(row, day):
    lower, upper = (local_datetime(row.get(key)) for key in ("effective_from", "effective_to"))
    return (lower is None or lower.date() <= day) and (upper is None or day <= upper.date())


def regular_matches(row, day):
    start, end = row.get("season_start_md"), row.get("season_end_md")
    month_day = day.isoformat()[5:]
    if start is not None and end is not None:
        in_season = start <= month_day <= end if start <= end else month_day >= start or month_day <= end
        if not in_season:
            return False
    day_text = day.isoformat()
    return (row["valid_from"] <= day_text and (row.get("valid_to") is None or day_text <= row["valid_to"])
            and day.isoweekday() in row["weekdays"] and effective_on(row, day))


def regular_times(row, day):
    result = []
    for field, next_day in (("opens_time", False), ("closes_time", row.get("closes_next_day")),
                            ("last_entry_time", row.get("last_entry_next_day"))):
        clock = row.get(field)
        result.append(datetime.combine(day + timedelta(days=bool(next_day)), time.fromisoformat(clock), SHANGHAI)
                      if clock is not None else None)
    return result


def _closed(row):
    return row.get("closed", False) or row.get("business_status") in {"closed", "cancelled"}


def _regular_view(rows, day):
    first = rows[0]
    closed = any(_closed(row) for row in rows)
    opens, closes, last = zip(*(regular_times(row, day) for row in rows))
    start = max(opens) if not closed and all(opens) else None
    end = min(closes) if not closed and all(closes) else None
    deadline = min((value for value in last if value is not None), default=None)
    if start is not None and end is not None and (start >= end or (deadline is not None and deadline < start)):
        start = end = deadline = None
    merged = {field: first.get(field) if all(row.get(field) == first.get(field) for row in rows) else fallback
              for field, fallback in (("reentry", "unknown"), ("reservation", "unknown"),
                                      ("ticket_required", None), ("ticket_scope", None))}
    if any(row.get("ticket_required") is True for row in rows):
        merged["ticket_required"] = True
    return {**first, **merged, "rule_id": first["regular_rule_id"], "business_date": day.isoformat(),
            "basis": "regular", "closed": closed, "opens_at": start, "closes_at": end,
            "last_entry_at": min(deadline, end) if deadline and end and not closed else None,
            "rule_ids": [row["regular_rule_id"] for row in rows],
            "raw_text": "\n".join(dict.fromkeys(row["raw_text"] for row in rows if row.get("raw_text"))) or None,
            "planning_note": REGULAR_NOTE + ("多条规则重叠，按保守时段处理。" if len(rows) > 1 else "")}


def regular_views(rows, day):
    segments = defaultdict(list)
    for row in sorted(rows, key=lambda row: row["regular_rule_id"]):
        segments[row.get("segment", 1)].append(row)
    views = [{**_regular_view(group, day), "segment": segment} for segment, group in segments.items()]
    return sorted(views, key=lambda view: (view["opens_at"] is None, view["opens_at"], view["segment"]))


def effective_opening_rules(place_id, day, dated_rows, regular_rows, *, include_demo=False):
    def applies(row):
        return (row["place_id"] == place_id and row.get("publish_status", "published") == "published"
                and row.get("planning_status", "reference") == "reference"
                and row.get("business_status") != "superseded" and (include_demo or not row.get("is_demo")))

    dated = [row for row in dated_rows if applies(row) and row["business_date"] == day.isoformat() and effective_on(row, day)]
    if dated:
        closed = [row for row in dated if _closed(row)]
        return [{**row, "basis": "dated", "closed": _closed(row), "rule_ids": [row["rule_id"]],
                 **{field: local_datetime(row.get(field)) for field in ("opens_at", "closes_at", "last_entry_at")}}
                for row in sorted(closed or dated, key=lambda row: (not row.get("opens_at"),
                                                                  local_datetime(row.get("opens_at")), row["rule_id"]))]
    return regular_views((row for row in regular_rows if applies(row) and regular_matches(row, day)), day)


def opening_identity(rule):
    return {"opening_rule_id": rule["rule_id"], "opening_basis": rule["basis"], "opening_rule_ids": rule["rule_ids"]}


def matches_opening(rule, detail):
    return (rule["rule_id"] == detail["opening_rule_id"] and rule["basis"] == detail.get("opening_basis", "dated")
            and rule["rule_ids"] == detail.get("opening_rule_ids", [detail["opening_rule_id"]]))


def opening_records(session, place_id, day):
    dated = session.scalars(select(OpeningRule).where(OpeningRule.place_id == place_id,
                                                      OpeningRule.business_date == day)).all()
    regular = session.scalars(select(RegularOpeningRule).where(RegularOpeningRule.place_id == place_id,
                                                               RegularOpeningRule.valid_from <= day)).all()
    return dated, regular


def opening_record(row):
    values = {column.key: getattr(row, column.key) for column in row.__table__.columns}
    return {key: value.isoformat() if isinstance(value, (date, time)) else value for key, value in values.items()}


def opening_for_place(session, place_id, day, *, include_demo=False):
    dated, regular = opening_records(session, place_id, day)
    views = effective_opening_rules(place_id, day, map(opening_record, dated), map(opening_record, regular),
                                    include_demo=include_demo)
    return views, dated + regular
