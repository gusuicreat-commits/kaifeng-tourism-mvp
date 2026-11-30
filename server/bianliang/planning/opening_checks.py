"""Check required visits against the catalog before requesting travel estimates."""

from datetime import date

from bianliang.content.diet import DishDiet
from bianliang.content.show_schedule import CONFLICT, CONFLICT_NOTE, sessions_on
from bianliang.planner.contract import Conflict, PlannerResult
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import (
    confirmed_closed, opening_window, session_start, sourced_closure, sourced_supply,
)
from bianliang.planning.facts import Facts, usable
from bianliang.planning.meals import clock_minute
from bianliang.planning.park_durations import ancestor_park
from bianliang.requirements.defaults import daily_window


def place_hours(facts, place_id, day, window):
    """Return None if a visit may fit, or the dated evidence for stopping."""
    place = facts.get("place", place_id)
    detail = {"place_id": place_id, "name": (place or {}).get("name"), "rule_ids": [], "hours": []}
    if sourced_closure(facts, "place", place_id, day):
        return {**detail, "reason": "closed"}
    if not usable(place):
        return {**detail, "reason": "unknown"}
    rules = facts.opening(place_id, day)
    unknown = not rules
    for rule in rules:
        detail["rule_ids"].extend(rule["rule_ids"])
        if confirmed_closed(facts, rule, day):
            continue
        span = opening_window(facts, rule, day)
        if span is None:
            unknown = True
            continue
        opens, closes, last = span
        start = max(opens, clock_minute(window["start"]))
        if start < min(closes, clock_minute(window["end"])) and (last is None or start <= last):
            return None
        detail["hours"].append({"start": opens, "end": closes, "last_entry": last})
    if unknown:
        return {**detail, "reason": "unknown"}
    if not detail["hours"] and not any(rule.get("segment", 1) == 1 for rule in rules):
        # A stand-alone "evening segment closed" record cannot prove all-day closure.
        return {**detail, "reason": "unknown"}
    return {**detail, "reason": "outside_hours" if detail["hours"] else "closed"}


def day_issue(facts, item, day, window, booking):
    kind = item["item_type"]
    if kind == "program":
        if booking and booking["kind"] == "booked_session":
            identity = booking["session_id"]
            session = facts.get("session", identity)
            if (session and session.get("program_id") == item["program_id"]
                    and session["business_date"] == str(day) and sourced_closure(facts, "session", identity, day)):
                return {"reason": "session_cancelled", "session_id": identity}
            if (not session or session.get("program_id") != item["program_id"]
                    or session_start(facts, session, day) is None):
                return {"reason": "unknown", "field": "commitments", "session_id": identity}
        program = facts.get("program", item["program_id"])
        if not usable(program):
            return None
        park = ancestor_park(facts, program["place_id"])
        if park:
            hours = place_hours(facts, park["place_id"], day, window)
            if hours and hours["reason"] != "unknown":
                return {"reason": hours["reason"], "places": [hours]}
        sessions, reason = sessions_on(facts, item["program_id"], day)
        if reason == "park_closed":
            return {"reason": "closed", "field": "sessions"}
        if sessions and all(not row.get("starts_at") and row.get("business_status") == "cancelled" and sourced_closure(facts, "session", row["session_id"], day)
                            for row in sessions):
            return {"reason": "session_cancelled", "session_id": sessions[0]["session_id"]}
        if not any(session_start(facts, row, day) is not None for row in sessions if row["business_date"] == str(day)):
            return {"reason": "unknown", "field": "sessions", **({"schedule_gap": CONFLICT, "message": CONFLICT_NOTE} if reason == CONFLICT else {})}
        return None
    if kind == "food":
        vendors = {row["vendor_id"] for row in facts.find("supply", food_id=item["food_id"])
                   if sourced_supply(facts, row, day)}
        if not vendors:
            return {"reason": "unknown", "field": "supply"}
    elif kind == "vendor":
        vendors = [item["vendor_id"]]
    elif kind == "place":
        detail = place_hours(facts, item["place_id"], day, window)
        return {"reason": detail["reason"], "places": [detail]} if detail else None
    else:
        return None
    places = []
    for vendor_id in sorted(vendors):
        vendor = facts.get("vendor", vendor_id)
        if sourced_closure(facts, "vendor", vendor_id, day):
            place = facts.get("place", vendor.get("place_id")) or {}
            places.append({"place_id": vendor["place_id"], "name": place.get("name"),
                           "vendor_id": vendor_id, "reason": "closed"})
            continue
        if not usable(vendor) or not vendor.get("place_id"):
            places.append({"vendor_id": vendor_id, "reason": "unknown"})
            continue
        detail = place_hours(facts, vendor["place_id"], day, window)
        if detail is None:
            return None
        places.append({**detail, "vendor_id": vendor_id})
    reasons = {row["reason"] for row in places}
    reason = "unknown" if "unknown" in reasons else "outside_hours" if "outside_hours" in reasons else "closed"
    return {"reason": reason, "places": places}


def check_openings(entries, document, rows, lodging, replan, *, priority="must"):
    from bianliang.planning.multiday import trip_dates
    from bianliang.planning.prepare import value
    from bianliang.planning.replan import covered_items, daily_document, with_retired_dates

    dates = trip_dates(document)
    covered = set()
    if replan:
        replan = with_retired_dates(replan, document)
        covered = covered_items(replan)
        dates = [date.fromisoformat(key) for key in replan["scope"]["dates"]]
    free = value(document, "free_days", [])
    windows = {day: daily_window(daily_document(document, replan, day) if replan else document, day)
               for day in dates}
    assigned = value(document, "day_assignments", {})
    facts = Facts(rows)
    diet = DishDiet(document)
    bookings = [b for b in lodging.get("commitments", []) if b["kind"] in ("booked_session", "booked_activity")
                and date.fromisoformat(b["date"]) in dates]
    booked = {b["item_id"] for b in bookings}
    targets = [(e["item_id"], None) for e in entries if e["priority"] == priority and e["item_id"] not in booked]
    if priority == "must":
        targets.extend((b["item_id"], b) for b in bookings)
    issues = []
    for item_id, booking in targets:
        item = facts.get("catalog", item_id)
        if item_id in covered or not usable(item):
            continue
        if item["item_type"] == "food" and diet.excludes(facts.diet_labels(item["food_id"])):
            continue
        failures = []
        for day, window in windows.items():
            if booking and booking["date"] != str(day):
                continue
            if not booking and (str(day) in free or assigned.get(item_id, str(day)) != str(day)):
                continue
            issue = day_issue(facts, item, day, window, booking)
            if issue is None:
                break
            failures.append({"date": str(day), "travel_window": window, **issue})
        else:
            if failures:
                issues.append({"item_id": item_id, "title": item["title"], "item_type": item["item_type"],
                               "days": failures, "confirmed": all(row["reason"] != "unknown" for row in failures)})
    return issues


def apply_opening_issues(snapshot, issues):
    """Keep unavailable dates out of the maintenance queue. Unknown dates remain actionable."""
    snapshot["opening_issues"] = issues
    for issue in issues:
        for day in issue["days"]:
            matching = [gap for gap in snapshot["gaps"] if gap.get("item_id") == issue["item_id"]
                        and gap["date"] == day["date"] and gap["field"] in
                        {"opening_rules", "sessions", "session_time", "supply", "commitments", "location"}]
            if day["reason"] != "unknown":
                snapshot["gaps"] = [gap for gap in snapshot["gaps"] if gap not in matching]
                continue
            if any(gap["requirement"] == "blocking" for gap in matching):
                continue
            field = day.get("field", "opening_rules")
            reason = {"sessions": "no_sessions_on_date", "supply": "supply_missing",
                      "commitments": "committed_activity_unavailable"}.get(field, "dated_rule_missing")
            snapshot["gaps"].append({"item_id": issue["item_id"], "object_id": issue["item_id"],
                                     "object_type": "catalog_item", "field": field, "reason": day.get("schedule_gap", reason),
                                     "date": day["date"], "requirement": "blocking", "kind": "facts",
                                     **({"message": day["message"]} if "message" in day else {})})
    snapshot["planner_input"] = None
    if any(issue["confirmed"] for issue in issues):
        snapshot["business_result"] = "proven_conflict"
    elif snapshot["business_result"] != "need_user_info":
        snapshot["business_result"] = "need_facts"


def opening_conflict(snapshot):
    issues = [issue for issue in snapshot["opening_issues"] if issue["confirmed"]]
    return PlannerResult(input_snapshot_id=snapshot["input_snapshot_id"], engine_version="opening-rules-v1",
                         policy_version=POLICY.policy_version, status="proven_conflict", solve_seconds=0,
                         stop_reason="required_visit_unavailable",
                         conflict=Conflict(involved_activity_ids=[], involved_items=list(dict.fromkeys(
                             issue["item_id"] for issue in issues)), constraints=["opening_hours"],
                             explanation_facts={"opening_issues": issues}))
