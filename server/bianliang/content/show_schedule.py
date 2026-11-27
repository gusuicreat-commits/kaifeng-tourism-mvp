from collections import defaultdict
from datetime import datetime, time, timedelta

from bianliang.content.opening import SHANGHAI, regular_matches
from bianliang.planning.availability import available_on
from bianliang.planning.facts import usable
from bianliang.planning.park_durations import ancestor_park

SHOW_KIND = "regular_show_session"
SHOW_NOTE = "按常规场次安排，出发前核实"
CONFLICT = "regular_show_schedule_conflict"
CONFLICT_NOTE = "常规场次来源的时间表不一致，当天的演出时间待核实。"


def timetable_groups(rows):
    by_clock = defaultdict(list)
    for row in sorted(rows, key=lambda row: row["regular_rule_id"]):
        by_clock[time.fromisoformat(row["starts_time"])].append(row)
    tables = defaultdict(set)
    groups = []
    stage_ends = {}
    for clock, rows_at_clock in sorted(by_clock.items()):
        stages = {row["stage_place_id"] for row in rows_at_clock if row.get("stage_place_id")}
        by_stage = defaultdict(list)
        for row in rows_at_clock:
            stage = row.get("stage_place_id")
            if stage is None and len(stages) > 1:
                return None
            stage = stage or next(iter(stages), None)
            tables[row["source_id"]].add((clock, stage))
            by_stage[stage].append(row)
        for stage, group in by_stage.items():
            for field in ("duration_min", "admission_time"):
                values = {row[field] for row in group if row.get(field) is not None}
                if len(values) > 1:
                    return None
            start = clock.hour * 60 + clock.minute
            if stage and stage_ends.get(stage, 0) > start:
                return None
            if stage:
                stage_ends[stage] = start + (specified(group, "duration_min") or 0)
            groups.append(group)
    return groups if len({frozenset(table) for table in tables.values()}) <= 1 else None


def specified(group, field):
    return next((row[field] for row in group if row.get(field) is not None), None)


def regular_selection(row):
    result = {key: row.get(key) for key in ("stage_place_id", "starts_at", "ends_at", "admission_deadline")}
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in result.items()}


def occurrence(group, day):
    first = group[0]
    start = datetime.combine(day, time.fromisoformat(first["starts_time"]), SHANGHAI)
    duration = specified(group, "duration_min")
    deadline = specified(group, "admission_time")
    return {**first, "session_id": f"regular:{first['regular_rule_id']}:{day}:{start:%H%M}",
            "regular_rule_ids": [row["regular_rule_id"] for row in group], "schedule_basis": "regular",
            "business_date": str(day), "starts_at": start.isoformat(), "stage_place_id": specified(group, "stage_place_id"),
            "ends_at": (start + timedelta(minutes=duration)).isoformat() if duration else None,
            "admission_deadline": datetime.combine(day, time.fromisoformat(deadline), SHANGHAI).isoformat() if deadline else None}


def sessions_on(facts, program_id, day):
    dated = [row for row in facts.find("session", program_id=program_id, business_date=str(day))
             if row.get("publish_status", "published") == "published"]
    if dated:
        stopped = [row for row in dated if row.get("business_status") == "cancelled" and not row.get("starts_at")
                   and row.get("planning_status", "reference") == "reference" and not row.get("is_demo")]
        return stopped or dated, None
    rules = [row for row in facts.find(SHOW_KIND, program_id=program_id) if usable(row) and regular_matches(row, day)
             and available_on(facts.get("source", row["source_id"]), day)]
    if not rules:
        return [], None
    program = facts.get("program", program_id)
    if not usable(program):
        return [], None
    from bianliang.planning.opening_checks import place_hours

    venue_park = ancestor_park(facts, program["place_id"], closed_on=day)
    park_ids = {park["place_id"] for row in rules
                if (park := ancestor_park(facts, row.get("stage_place_id"), closed_on=day))}
    if venue_park:
        park_ids.add(venue_park["place_id"])
    closed = {place_id for place_id in park_ids
              if (hours := place_hours(facts, place_id, day, {"start": "00:00", "end": "24:00"})) and hours["reason"] == "closed"}
    if venue_park and venue_park["place_id"] in closed:
        return [], "park_closed"
    groups = timetable_groups(rules)
    if groups is None:
        return [], CONFLICT
    sessions = []
    for group in groups:
        stage_park = ancestor_park(facts, specified(group, "stage_place_id"), closed_on=day)
        if not stage_park or stage_park["place_id"] not in closed:
            sessions.append(occurrence(group, day))
    return sessions, None if sessions else "park_closed"
