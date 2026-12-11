from itertools import pairwise
from collections import Counter, defaultdict
from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select

from bianliang.content.maintenance.opening_segments import calendar_days, segment_overlap, validity
from bianliang.content.maintenance.records import (
    MODELS, REFERENCE_MODELS, canonical, effective_payload, identity, record_diff, record_schema, snapshot,
)
from bianliang.content.opening import REGULAR_KIND, regular_matches, regular_times
from bianliang.content.show_schedule import CONFLICT, SHOW_KIND, timetable_groups

SHANGHAI = ZoneInfo("Asia/Shanghai")
UNKNOWN = re.compile(r"unknown|未知|不详|待定|未公布|未提供|待核实|暂无", re.I)
REFERENCES = {
    "place": {"parent_place_id": "place", "superseded_by": "place"},
    "program": {"place_id": "place"},
    "show_session": {"program_id": "program", "stage_place_id": "place"},
    "opening_rule": {"place_id": "place"}, "vendor": {"place_id": "place"},
    SHOW_KIND: {"program_id": "program", "stage_place_id": "place", "source_id": "source"},
    REGULAR_KIND: {"place_id": "place"},
    "food_supply": {"food_id": "food", "vendor_id": "vendor"},
    "ticket_product": {"place_id": "place"},
    "ticket_coverage": {"ticket_product_id": "ticket_product"},
    "program_ticket_inclusion": {"program_id": "program", "ticket_product_id": "ticket_product"},
    "place_entrance": {"place_id": "place", "entrance_place_id": "place"},
    "catalog_item": {"place_id": "place", "program_id": "program", "food_id": "food", "vendor_id": "vendor"},
    "fact_evidence": {"source_id": "source"},
}


def issue(code, field=None, **detail):
    return {"code": code, **({"field": field} if field else {}), **detail}


def regular_dates(payload):
    errors = []
    weekdays = payload["weekdays"]
    if not weekdays or len(set(weekdays)) != len(weekdays) or any(day not in range(1, 8) for day in weekdays):
        errors.append(issue("invalid_weekdays", "weekdays"))
    if payload["valid_to"] and payload["valid_to"] < payload["valid_from"]:
        errors.append(issue("end_precedes_start", "valid_to"))
    if (payload["season_start_md"] is None) != (payload["season_end_md"] is None):
        errors.append(issue("season_bounds_required"))
    for field in ("season_start_md", "season_end_md"):
        if payload[field] is not None:
            try:
                date.fromisoformat(f"2000-{payload[field]}")
            except ValueError:
                errors.append(issue("invalid_month_day", field))
    show = "starts_time" in payload
    for field in (("starts_time", "admission_time") if show else ("opens_time", "closes_time", "last_entry_time")):
        if payload[field] is not None:
            clock = time.fromisoformat(payload[field])
            if clock.tzinfo is not None or clock.second or clock.microsecond:
                errors.append(issue("local_minute_required", field))
    if show:
        if payload["duration_min"] is not None and payload["duration_min"] <= 0:
            errors.append(issue("invalid_duration", "duration_min"))
        if payload["admission_time"] and payload["admission_time"] > payload["starts_time"]:
            errors.append(issue("admission_after_activity", "admission_time"))
        return errors
    start, end, deadline = regular_times(payload, date.fromisoformat(payload["valid_from"]))
    if payload["closed"]:
        if any((start, end, deadline, payload["closes_next_day"], payload["last_entry_next_day"])):
            errors.append(issue("closed_rule_has_hours"))
        return errors
    if start is None or end is None:
        errors.append(issue("opening_times_required"))
    elif end <= start:
        errors.append(issue("end_must_follow_start", "closes_time"))
    if ((deadline and ((start and deadline < start) or (end and deadline > end)))
            or (payload["last_entry_next_day"] and deadline is None)):
        errors.append(issue("invalid_last_entry", "last_entry_time"))
    return errors


def overlapping_show_schedule(rows):
    bounds = [(row, *validity(row)) for row in rows]
    boundaries = sorted({point for _, start, stop in bounds for point in (start, stop)})
    checked = set()
    for start, stop in pairwise(boundaries):
        active = [row for row, lower, upper in bounds if lower <= start < upper]
        if len(active) < 2:
            continue
        for day in calendar_days(start, stop, any(row.get("season_start_md") for row in active)):
            matching = [row for row in active if regular_matches(row, day)]
            keys = tuple(sorted(row["regular_rule_id"] for row in matching))
            if keys not in checked and timetable_groups(matching) is None:
                return {"business_date": str(day), "rule_ids": list(keys)}
            checked.add(keys)
    return None


class Validation:
    def __init__(self, session, change_set, changes):
        self.session, self.change_set, self.changes = session, change_set, changes
        self.current = {kind: {identity(kind, snapshot(row)): snapshot(row) for row in session.scalars(select(model))}
                        for kind, model in MODELS.items()}
        self.effective = {kind: dict(rows) for kind, rows in self.current.items()}
        self.effective["facility"] = {row.facility_id: snapshot(row)
                                      for row in session.scalars(select(REFERENCE_MODELS["facility"]))}
        self.parsed, self.results = {}, {}

    def structure(self, change):
        errors = []
        current = self.current[change.object_type].get(change.object_id)
        if not change.object_id:
            errors.append(issue("object_id_required"))
        if change.operation == "create":
            if current:
                errors.append(issue("object_already_exists"))
            if change.base_revision is not None:
                errors.append(issue("base_revision_not_allowed"))
        else:
            if current is None:
                errors.append(issue("object_not_found"))
            if change.base_revision is None:
                errors.append(issue("base_revision_required"))
        if change.operation == "withdraw":
            if current:
                self.parsed[change.change_id] = {**current, **change.payload, "publish_status": "withdrawn"}
                extra = set(change.payload) - ({"superseded_by"} if change.object_type == "place" else set())
                if extra:
                    errors.append(issue("withdraw_fields_not_allowed", fields=sorted(extra)))
                successor = change.payload.get("superseded_by")
                if successor is not None and not isinstance(successor, str):
                    errors.append(issue("invalid_structure", "superseded_by"))
            return errors
        payload = effective_payload(change, current)
        if change.object_type == SHOW_KIND:
            for field in ("starts_time", "admission_time"):
                clock = payload.get(field)
                if clock is not None and (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::00)?", clock)):
                    return errors + [issue("local_minute_required", field)]
        try:
            parsed = record_schema(change.object_type).model_validate(payload).model_dump(mode="json")
        except ValidationError as error:
            return errors + [issue("invalid_structure", errors=error.errors(include_url=False, include_context=False, include_input=False))]
        if identity(change.object_type, parsed) != change.object_id:
            errors.append(issue("object_id_mismatch"))
        self.parsed[change.change_id] = parsed
        return errors

    def related(self, kind, payload):
        refs = [(target, payload.get(field), field) for field, target in REFERENCES.get(kind, {}).items()]
        if kind in ("price_rule", "fact_evidence"):
            refs.append((canonical(payload["object_type"]), payload["object_id"], "object_id"))
        elif kind == "ticket_coverage":
            refs.append((canonical(payload["covered_type"]), payload["covered_id"], "covered_id"))
        return refs

    def references(self, kind, payload):
        errors = []
        for target, object_id, field in self.related(kind, payload):
            if object_id is None:
                continue
            if str(object_id) not in self.effective.get(target, {}):
                errors.append(issue("reference_not_found", field, object_type=target, object_id=str(object_id)))
        if kind == "catalog_item":
            targets = [key for key in ("place", "program", "food", "vendor") if payload.get(key + "_id") is not None]
            if targets != [payload["item_type"]]:
                errors.append(issue("catalog_target_mismatch"))
            target = self.effective[payload["item_type"]].get(payload.get(payload["item_type"] + "_id"))
            if payload["publish_status"] == "published" and target and target["publish_status"] != "published":
                errors.append(issue("catalog_target_not_published"))
        if kind == "program_ticket_inclusion" and payload.get("inclusion_status") == "included_in_park_ticket":
            program = self.effective["program"].get(payload.get("program_id"))
            if program is not None and not program.get("place_id"):
                errors.append(issue("program_place_required", "program_id"))
        if kind == "place":
            for field in ("parent_place_id", "superseded_by"):
                seen, next_id = {payload["place_id"]}, payload.get(field)
                while next_id:
                    if next_id in seen:
                        errors.append(issue("cyclic_reference", field))
                        break
                    seen.add(next_id)
                    next_id = self.effective["place"].get(next_id, {}).get(field)
        return errors

    def dates(self, kind, payload):
        errors = []
        lower, upper = payload.get("effective_from"), payload.get("effective_to")
        if lower and upper and datetime.fromisoformat(upper) <= datetime.fromisoformat(lower):
            errors.append(issue("end_must_follow_start", "effective_to"))
        if kind in (REGULAR_KIND, SHOW_KIND):
            return errors + regular_dates(payload)
        if kind not in ("show_session", "opening_rule"):
            return errors
        start_key, end_key = ("starts_at", "ends_at") if kind == "show_session" else ("opens_at", "closes_at")
        day = payload.get("business_date")
        start, end = payload.get(start_key), payload.get(end_key)
        if kind == "show_session" and not start and (payload["business_status"] != "cancelled" or end or payload.get("admission_deadline")):
            errors.append(issue("session_start_required", start_key))
        if (kind == "show_session" or start or end) and not day:
            errors.append(issue("business_date_required", "business_date"))
        if start and datetime.fromisoformat(start).astimezone(SHANGHAI).date().isoformat() != day:
            errors.append(issue("local_date_mismatch", start_key))
        if start and end and datetime.fromisoformat(end) <= datetime.fromisoformat(start):
            errors.append(issue("end_must_follow_start", end_key))
        deadline = payload.get("admission_deadline") if kind == "show_session" else payload.get("last_entry_at")
        if deadline:
            limit = start if kind == "show_session" else end
            deadline_day = datetime.fromisoformat(deadline).astimezone(SHANGHAI).date()
            overnight_entry = (kind == "opening_rule" and day and start and end
                               and (deadline_day - date.fromisoformat(day)).days == 1
                               and deadline_day == datetime.fromisoformat(end).astimezone(SHANGHAI).date())
            if day and deadline_day.isoformat() != day and not overnight_entry:
                errors.append(issue("local_date_mismatch", "admission_deadline" if kind == "show_session" else "last_entry_at"))
            if limit and datetime.fromisoformat(deadline) > datetime.fromisoformat(limit):
                errors.append(issue("admission_after_activity"))
        return errors

    def sources(self, change, payload):
        if change.object_type == "source":
            return [], []
        if change.object_type == "fact_evidence":
            ids, notes = [payload["source_id"]], [payload.get("note") or ""]
        else:
            ids, notes = list(payload.get("source_ids") or []), []
            if change.object_type == SHOW_KIND:
                ids.append(payload["source_id"])
            for evidence in self.effective["fact_evidence"].values():
                if (canonical(evidence["object_type"]) == change.object_type and evidence["object_id"] == change.object_id
                        and evidence["publish_status"] == "published"):
                    ids.append(evidence["source_id"])
                    notes.append(evidence.get("note") or "")
            if change.object_type == "catalog_item":
                target = payload["item_type"]
                target_id = payload.get(target + "_id")
                target_payload = self.effective[target].get(target_id, {})
                ids.extend(target_payload.get("source_ids") or [])
                ids.extend(e["source_id"] for e in self.effective["fact_evidence"].values()
                           if canonical(e["object_type"]) == target and e["object_id"] == target_id and e["publish_status"] == "published")
        errors = [] if ids else [issue("source_required")]
        for source_id in sorted(set(ids)):
            source = self.effective["source"].get(source_id)
            if not source or source["publish_status"] != "published":
                errors.append(issue("source_not_found", "source_ids", source_id=source_id))
            elif source:
                notes.extend(str(source.get(field) or "") for field in ("name", "locator", "planning_note"))
        return errors, notes

    def unknown_values(self, kind, payload, notes):
        errors = []
        required_text = {column.key for column in MODELS[kind].__table__.primary_key.columns}
        required_text.update(field for field in ("name", "title", "object_type", "object_id", "covered_id") if field in payload)
        for field in required_text:
            if isinstance(payload.get(field), str) and not payload[field].strip():
                errors.append(issue("empty_required_field", field))
        if payload.get("validation_status") == "verified":
            missing = [field for field in ("verification_method", "verified_at", "reviewer") if not payload.get(field)]
            if missing:
                errors.append(issue("verification_metadata_required", fields=missing))
        hints = [str(payload.get(key) or "") for key in ("raw_text", "evidence_note", "planning_note", "price_band_text")]
        hints += notes + [self.change_set.source_note]
        unresolved = payload.get("unresolved_refs", {})
        if kind == "price_rule" and payload.get("amount_minor") == 0 and any(UNKNOWN.search(note) for note in hints):
            errors.append(issue("unknown_is_not_zero", "amount_minor"))
        for field, raw in unresolved.items():
            if UNKNOWN.search(str(raw)) and (payload.get(field) is False or payload.get(field) == 0):
                errors.append(issue("unknown_value_overwritten", field))
        if kind in ("opening_rule", REGULAR_KIND) and payload.get("ticket_required") is False:
            if any(UNKNOWN.search(note) and re.search(r"ticket|门票|收费", note, re.I) for note in hints):
                errors.append(issue("unknown_is_not_false", "ticket_required"))
        if payload.get("amount_minor") is not None and payload["amount_minor"] < 0:
            errors.append(issue("negative_price", "amount_minor"))
        if payload.get("suggested_stay_min") is not None and payload["suggested_stay_min"] <= 0:
            errors.append(issue("invalid_duration", "suggested_stay_min"))
        for field, bound in (("latitude", 90), ("longitude", 180)):
            if payload.get(field) is not None and abs(payload[field]) > bound:
                errors.append(issue("coordinate_out_of_range", field))
        return errors

    def duplicate_sessions(self, change, payload):
        if change.object_type != "show_session" or change.operation == "withdraw":
            return []
        if not payload.get("starts_at"):
            return []
        duplicates = [row["session_id"] for row in self.effective["show_session"].values()
                      if row["session_id"] != change.object_id and row["publish_status"] == "published"
                      and row["program_id"] == payload["program_id"] and row["business_date"] == payload["business_date"]
                      and row.get("starts_at") and datetime.fromisoformat(row["starts_at"]) == datetime.fromisoformat(payload["starts_at"])]
        return [issue("possible_duplicate_session", session_ids=sorted(duplicates))] if duplicates else []

    def validate_show_schedules(self):
        affected = defaultdict(set)
        for change in self.changes:
            if change.object_type == SHOW_KIND:
                for row in (self.current[SHOW_KIND].get(change.object_id), self.parsed.get(change.change_id)):
                    if row:
                        affected[row["program_id"]].add(change.change_id)
        for program_id, changes in affected.items():
            rules = [row for row in self.effective[SHOW_KIND].values() if row["program_id"] == program_id
                     and row["publish_status"] == "published" and row["business_status"] not in ("superseded", "cancelled", "closed")]
            conflict = overlapping_show_schedule(rules)
            if conflict:
                for change_id in changes:
                    self.results[change_id]["errors"].append(issue(CONFLICT, program_id=program_id, **conflict))

    def validate_show_identity(self):
        # 已确认的行程按场次编号找场次：某天原本就有的同一场演出（节目、时刻、舞台相同），换版时不能换编号。
        def slot(row):
            return row["program_id"], time.fromisoformat(str(row["starts_time"])), row.get("stage_place_id")

        ended = []
        for change in self.changes:
            if change.object_type != SHOW_KIND or change.operation != "update":
                continue
            old, new = self.current[SHOW_KIND].get(change.object_id), self.parsed.get(change.change_id)
            if old and new and validity(new)[1] < validity(old)[1]:
                ended.append((old, validity(new)[1]))
        for change in self.changes:
            row = self.parsed.get(change.change_id)
            if change.object_type != SHOW_KIND or change.operation != "create" or not row:
                continue
            for old, cut in ended:
                if slot(old) != slot(row):
                    continue
                start, stop = max(validity(old)[0], validity(row)[0], cut), min(validity(old)[1], validity(row)[1])
                seasonal = any(item.get("season_start_md") for item in (old, row))
                if start < stop and any(regular_matches(old, day) and regular_matches(row, day)
                                        for day in calendar_days(start, stop, seasonal)):
                    self.results[change.change_id]["errors"].append(
                        issue("session_slot_reissued", "regular_rule_id", previous_rule_id=old["regular_rule_id"]))
                    break

    def validate_segments(self):
        affected = defaultdict(set)
        for change in self.changes:
            if change.object_type == REGULAR_KIND:
                for row in (self.current[REGULAR_KIND].get(change.object_id), self.parsed.get(change.change_id)):
                    if row:
                        affected[row["place_id"]].add(change.change_id)
        for place_id, changes in affected.items():
            rows = [row for row in self.effective[REGULAR_KIND].values() if row["place_id"] == place_id
                    and row["publish_status"] == "published" and row["business_status"] != "superseded"]
            if len({row["segment"] for row in rows}) < 2:
                continue
            conflict = segment_overlap(rows)
            if not conflict and any(row["is_demo"] for row in rows):
                conflict = segment_overlap([row for row in rows if not row["is_demo"]])
            if conflict:
                for change_id in changes:
                    self.results[change_id]["errors"].append(issue("overlapping_opening_segments", "segment",
                                                                 place_id=place_id, **conflict))

    def validate_ticket_inclusions(self):
        affected = defaultdict(set)
        affected_coverage = defaultdict(set)

        def coverage_target(row):
            if row.get("covered_type") == "program":
                return row.get("covered_id"), None
            if row.get("covered_type") == "session":
                session_row = self.effective["show_session"].get(row.get("covered_id"))
                if not session_row:
                    return None, None
                day = session_row.get("business_date")
                return session_row.get("program_id"), (date.fromisoformat(day) if day else None)
            return None, None

        def effective_day(value):
            return datetime.fromisoformat(value).astimezone(SHANGHAI).date() if value else None

        def dates_overlap(day, start, end):
            if day is None:
                return True
            return (start is None or start <= day) and (end is None or day <= end)

        for change in self.changes:
            if change.object_type == "program_ticket_inclusion":
                for row in (self.current["program_ticket_inclusion"].get(change.object_id), self.parsed.get(change.change_id)):
                    if row:
                        affected[row["program_id"], row.get("ticket_product_id")].add(change.change_id)
                        if row.get("ticket_product_id"):
                            affected_coverage[row["program_id"], row["ticket_product_id"]].add(change.change_id)
            elif change.object_type == "ticket_coverage":
                for row in (self.current["ticket_coverage"].get(change.object_id), self.parsed.get(change.change_id)):
                    if row:
                        program_id, _ = coverage_target(row)
                        if program_id:
                            affected_coverage[program_id, row["ticket_product_id"]].add(change.change_id)
            elif change.object_type == "show_session":
                for row in (self.current["show_session"].get(change.object_id), self.parsed.get(change.change_id)):
                    if not row or not row.get("program_id"):
                        continue
                    for cov in self.effective["ticket_coverage"].values():
                        if cov.get("covered_type") == "session" and cov.get("covered_id") == change.object_id:
                            affected_coverage[row["program_id"], cov["ticket_product_id"]].add(change.change_id)
        for (program_id, ticket_product_id), changes in affected.items():
            rows = [row for row in self.effective["program_ticket_inclusion"].values()
                    if row["program_id"] == program_id and row.get("ticket_product_id") == ticket_product_id
                    and row["publish_status"] == "published"
                    and row["business_status"] not in ("superseded", "cancelled", "closed")]
            if len({row["inclusion_status"] for row in rows}) < 2:
                continue
            conflict = False
            for index, left in enumerate(rows):
                left_start, left_end = effective_day(left.get("effective_from")), effective_day(left.get("effective_to"))
                for right in rows[index + 1:]:
                    if left["inclusion_status"] == right["inclusion_status"]:
                        continue
                    right_start, right_end = effective_day(right.get("effective_from")), effective_day(right.get("effective_to"))
                    # 与规划端 opening.effective_on 保持一致：按上海本地日、起止日均含当日判断重叠。
                    if (left_end is None or right_start is None or left_end >= right_start) and (
                        right_end is None or left_start is None or right_end >= left_start
                    ):
                        conflict = True
                        break
                if conflict:
                    break
            if conflict:
                for change_id in changes:
                    self.results[change_id]["errors"].append(issue(
                        "conflicting_ticket_inclusion", "inclusion_status",
                        program_id=program_id, ticket_product_id=ticket_product_id,
                    ))
        for (program_id, ticket_product_id), changes in affected_coverage.items():
            coverages = [
                day for row in self.effective["ticket_coverage"].values()
                if row["ticket_product_id"] == ticket_product_id
                and row["publish_status"] == "published"
                for target_program, day in (coverage_target(row),)
                if target_program == program_id
            ]
            if not coverages:
                continue
            separations = [
                (effective_day(row.get("effective_from")), effective_day(row.get("effective_to")))
                for row in self.effective["program_ticket_inclusion"].values()
                if row["program_id"] == program_id
                and row.get("ticket_product_id") == ticket_product_id
                and row["inclusion_status"] == "separate_ticket"
                and row["publish_status"] == "published"
                and row["business_status"] not in ("superseded", "cancelled", "closed")
            ]
            if any(dates_overlap(day, start, end) for day in coverages for start, end in separations):
                for change_id in changes:
                    self.results[change_id]["errors"].append(issue(
                        "ticket_coverage_inclusion_conflict", "inclusion_status",
                        program_id=program_id, ticket_product_id=ticket_product_id,
                    ))
        for change in self.changes:
            if change.object_type != "program_ticket_inclusion" or change.operation == "withdraw":
                continue
            payload = self.parsed.get(change.change_id)
            if not payload or payload.get("inclusion_status") != "included_in_park_ticket" or payload.get("ticket_product_id"):
                continue
            program = self.effective["program"].get(payload["program_id"])
            place_ids, current_place = set(), program.get("place_id") if program else None
            while current_place and current_place not in place_ids:
                place_ids.add(current_place)
                current_place = self.effective["place"].get(current_place, {}).get("parent_place_id")
            if not place_ids:
                continue
            place_tickets = sorted({
                row["ticket_product_id"]
                for row in self.effective["ticket_coverage"].values()
                if row["covered_type"] == "place" and row["covered_id"] in place_ids
                and row["publish_status"] == "published"
                and (tp := self.effective["ticket_product"].get(row["ticket_product_id"]))
                and tp["publish_status"] == "published"
                and tp["business_status"] not in ("superseded", "cancelled", "closed")
            })
            if len(place_tickets) > 1:
                self.results[change.change_id]["warnings"].append(issue(
                    "generic_inclusion_with_multiple_park_tickets", "ticket_product_id",
                    place_id=program["place_id"], ticket_product_ids=place_tickets,
                ))

    def run(self):
        counts = Counter((change.object_type, change.object_id) for change in self.changes)
        for change in self.changes:
            errors = self.structure(change)
            if counts[change.object_type, change.object_id] > 1:
                errors.append(issue("multiple_changes_for_object"))
            self.results[change.change_id] = {"errors": errors, "warnings": []}
            if change.change_id in self.parsed:
                self.effective[change.object_type][change.object_id] = self.parsed[change.change_id]
        for change in self.changes:
            result = self.results[change.change_id]
            if result["errors"]:
                continue
            payload = self.parsed[change.change_id]
            result["errors"].extend(self.references(change.object_type, payload))
            if change.operation != "withdraw":
                errors, notes = self.sources(change, payload)
                result["errors"].extend(errors + self.dates(change.object_type, payload) + self.unknown_values(change.object_type, payload, notes))
                result["warnings"] = self.duplicate_sessions(change, payload)
                if payload.get("planning_status") == "candidate":
                    result["warnings"].append(issue("candidate_not_plannable", "planning_status", message="该资料为候选，不会进入规划"))
                if change.operation == "update":
                    current = self.current[change.object_type][change.object_id]
                    if not record_diff(current, effective_payload(change, current)):
                        result["warnings"].append(issue("no_field_changes"))
                if change.object_type == "fact_evidence":
                    key = lambda row: (canonical(row["object_type"]), row["object_id"], row["source_id"], row.get("field") or "")
                    if any(key(row) == key(payload) and str(row["evidence_id"]) != change.object_id
                           for row in self.effective["fact_evidence"].values()):
                        result["errors"].append(issue("duplicate_evidence"))
        if not any(result["errors"] for result in self.results.values()):
            self.validate_segments()
            self.validate_show_schedules()
            self.validate_show_identity()
            self.validate_ticket_inclusions()
        for change in self.changes:
            change.validation = self.results[change.change_id]
        self.change_set.status = "draft" if any(result["errors"] for result in self.results.values()) else "validated"
        self.session.flush()
        return self.parsed


def validate(session, change_set, changes):
    return Validation(session, change_set, changes).run()
