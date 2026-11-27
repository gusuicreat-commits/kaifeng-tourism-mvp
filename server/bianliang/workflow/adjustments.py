from collections import Counter
from copy import deepcopy
from datetime import date, timedelta

from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planner.policy import POLICY
from bianliang.planning.prepare import value
from bianliang.planning.replan import base_days
from bianliang.requirements.defaults import effective_value, window_for_day
from bianliang.workflow.models import ChangeProposal
from bianliang.workflow.state import proposal_versions
from bianliang.workspace.models import Trip


def clock(minutes):
    return f"{minutes // 60:02}:{minutes % 60:02}"


def changes_for(snapshot, report):
    document = snapshot["document"]
    dates = [day["date"] for day in snapshot["days"]]
    free_days = set(value(document, "free_days", []))
    involved = set(report.involved["items"])
    options = [row for row in snapshot["activities"] if set(row["satisfies_items"]) & involved]
    affected_dates = sorted({row["date"] for row in options}) or dates
    entries = [entry for entry in snapshot["entries"] if entry["item_id"] in involved and entry["priority"] == "must"
               and entry["item_id"] not in snapshot.get("covered_items", [])]
    fixed = {row["item_id"] for row in snapshot.get("commitments", []) if row["kind"] in ("booked_session", "booked_activity")}
    free_day_conflicts = {constraint.partition(":")[2] for constraint in report.constraints if constraint.startswith("free_day:")}
    for need in snapshot.get("meal_needs", []):
        if need.get("required") and f"meal:{need['need_id']}" in report.constraints:
            yield {"adjustment": "relax_required_meal", "date": need["date"], "meal": need["meal"]}
    for day in sorted(free_day_conflicts):
        if day in free_days:
            yield {"adjustment": "cancel_free_day", "date": day}
    if any(constraint.startswith("default_rest:") for constraint in report.constraints):
        yield {"adjustment": "close_default_rest"}
        yield {"adjustment": "shorten_rest", "minutes": 30}
    elif any(constraint.startswith("rest:") for constraint in report.constraints):
        windows = value(document, "rest", {}).get("windows", [])
        if any(window["duration_min"] > 15 for window in windows):
            yield {"adjustment": "shorten_rest", "minutes": 15}
    time_conflict = ("available_window_min" in report.explanation_facts if hasattr(report, "explanation_facts") else False) or any(
        token in constraint for constraint in report.constraints for token in ("must:", "rest:", "meal:", "commitment:", "time", "window", "session", "path"))
    for day in affected_dates if time_conflict else []:
        if day in free_days:
            continue
        window = next(row for row in snapshot["days"] if row["date"] == day)
        for minutes in (30, 60):
            if window["window_end"] + minutes <= 1440:
                yield {"adjustment": "extend_window", "date": day, "end": clock(window["window_end"] + minutes)}
            if window["window_start"] - minutes >= 0 and not ((snapshot.get("replan") or {}).get("scope", {}).get("anchor") and day == dates[0]):
                yield {"adjustment": "extend_window", "date": day, "start": clock(window["window_start"] - minutes)}
    for entry in entries:
        if entry["item_id"] in fixed:
            continue
        for target in ("want", "backup", "remove"):
            yield {"adjustment": "downgrade_must", "item_id": entry["item_id"], "priority": target}
    for entry in entries:
        identity = entry["item_id"]
        duration = value(document, "visit_durations", {}).get(identity)
        eligible = [row for row in options if row["item_id"] == identity and row["kind"] in ("park_visit", "visit", "food")
                    and not row.get("satisfies_meals") and row.get("fixed_start") is None]
        if duration and duration["minutes"] > 30 and eligible and identity not in fixed:
            yield {"adjustment": "shorten_stay", "item_id": identity,
                   "minutes": max(30, int(duration["minutes"] * .75 / 5) * 5)}
    assignments = value(document, "day_assignments", {})
    replan = snapshot.get("replan")
    original_dates = {identity: day["date"] for day in base_days(replan) for row in day["activities"]
                      for identity in row["satisfies_items"]} if replan else {}
    for entry in entries:
        identity = entry["item_id"]
        if identity in fixed:
            continue
        source_date = assignments.get(identity) or original_dates.get(identity)
        available = {row["date"] for row in options if identity in row["satisfies_items"]}
        if source_date or len(available) > 1:
            for day in sorted((available & set(dates)) - free_days - {source_date}):
                yield {"adjustment": "move_to_other_day", "item_id": identity, "date": day}
    span = value(document, "dates")
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date"))
    if (end - start).days < 2 and str(end) in dates:
        yield {"adjustment": "add_day", "date": str(end + timedelta(days=1)), "needs_overnight": str(end)}
    for field in ("budget", "walking_limit"):
        if document[field].get("strength") == "hard" and any(field in constraint for constraint in report.constraints):
            yield {"adjustment": "relax_condition", "field": field, "direction": "increase_limit"}


def apply_hypotheses(document, entries, payloads, *, new_value=None):
    document, entries = deepcopy(document), deepcopy(entries)
    changed_fields = []
    for payload in payloads:
        kind = payload["adjustment"]
        field = None
        if kind == "extend_window":
            field = "day_windows"
            windows = effective_value(document, field)
            current = window_for_day(windows, payload["date"])
            windows.setdefault("overrides", {})[payload["date"]] = {
                **current, **{key: payload[key] for key in ("start", "end") if key in payload},
            }
            document[field] = {**document.get(field, {}), "state": "value", "value": windows}
        elif kind in ("move_to_other_day", "shorten_stay"):
            field = "day_assignments" if kind == "move_to_other_day" else "visit_durations"
            values = value(document, field, {})
            values[payload["item_id"]] = payload["date"] if kind == "move_to_other_day" else {"minutes": payload["minutes"]}
            document[field] = {"state": "value", "value": values, "strength": None}
        elif kind == "add_day":
            field = "dates"
            document[field]["value"]["end_date"] = payload["date"]
        elif kind == "relax_required_meal":
            field = "meal_authorizations"
            for meal in document[field]["value"]["meals"]:
                if meal["date"] == payload["date"] and meal["meal"] == payload["meal"]:
                    meal["required"] = False
        elif kind == "cancel_free_day":
            field = "free_days"
            document[field]["value"] = [day for day in value(document, field, []) if day != payload["date"]]
        elif kind in ("close_default_rest", "shorten_rest"):
            field = "rest"
            windows = value(document, field, {}).get("windows", [])
            if kind == "shorten_rest":
                windows = windows or [{"start": "00:00", "end": "24:00", "duration_min": payload["minutes"]}]
                for window in windows:
                    window["duration_min"] = min(window["duration_min"], payload["minutes"])
            else:
                windows = []
            document[field] = {"state": "value", "value": {"needed": bool(windows), "windows": windows}, "strength": None}
        elif kind == "downgrade_must":
            if payload["priority"] == "remove":
                entries = [entry for entry in entries if entry["item_id"] != payload["item_id"]]
            else:
                for entry in entries:
                    if entry["item_id"] == payload["item_id"]:
                        entry["priority"] = payload["priority"]
        elif kind == "relax_condition":
            if new_value is None:
                raise ValueError("new_value_required")
            field = payload["field"]
            document[field]["value"] = deepcopy(new_value)
        if field:
            changed_fields.append(field)
    return document, entries, list(dict.fromkeys(changed_fields))


def generate_adjustments(session, ctx, snapshot, report):
    from bianliang.workflow.trials import create_trial

    counts, total, trials = Counter(), 0, 0
    versions = proposal_versions(session.get(Trip, ctx.job.trip_id))
    source = session.get(PlanningInputSnapshot, report.input_snapshot_id)
    by_kind = {}
    for change in changes_for(snapshot, report):
        bucket = by_kind.setdefault(change["adjustment"], [])
        if len(bucket) < POLICY.max_adjustments_per_kind:
            bucket.append(change)
    ordered = [bucket[index] for index in range(POLICY.max_adjustments_per_kind)
               for bucket in by_kind.values() if len(bucket) > index]
    for change in ordered:
        kind = change["adjustment"]
        if total >= 10:
            break
        if counts[kind] >= POLICY.max_adjustments_per_kind:
            continue
        payload = {**change, "dates": [change["date"]] if "date" in change else [row["date"] for row in snapshot["days"]],
                   "affected_items": [change["item_id"]] if "item_id" in change else report.involved["items"],
                   "affected_commitments": [row["commitment_id"] for row in snapshot.get("commitments", [])
                                            if row["date"] == change.get("date")]}
        proposal = ChangeProposal(trip_id=ctx.job.trip_id, kind="conflict_adjustment", payload=payload,
            conflict_report_id=report.report_id, premise_status="not_needed", status="open", expected_versions=versions,
            validation_status="direction_only" if kind == "relax_condition" else "unverified")
        session.add(proposal)
        session.flush()
        if kind != "relax_condition" and trials < POLICY.max_trials:
            create_trial(session, proposal, source, snapshot, ctx.job)
            trials += 1
        elif kind != "relax_condition":
            proposal.trial_result = {"reason": "trial_limit", "message": "未试算"}
        counts[kind] += 1
        total += 1
