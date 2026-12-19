from collections import defaultdict
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bianliang.expenses.service import live_plan_expenses
from bianliang.itinerary.affected_facts import withdrawn_activities
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.progress import (
    activity_progress, effective_events, events_for_trip, in_progress_window, local_minute, progress_by_activity,
)
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planner.traffic import peak_extra
from bianliang.planning.meals import frozen_meal_content
from bianliang.workspace.service import get_trip


def current_time() -> datetime:
    return datetime.now(UTC)


def planned_start(day, activity):
    midnight = datetime.combine(date.fromisoformat(day["date"]), time(), ZoneInfo("Asia/Shanghai"))
    return midnight + timedelta(minutes=activity["start"])


def projected_delays(day, states, now):
    if day["date"] != now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat():
        return {}
    rows = [row for row in day["activities"] if not row.get("parent_activity_id")]
    anchors = [(index, row, states[row["activity_id"]]) for index, row in enumerate(rows)
               if states.get(row["activity_id"], {}).get("state") in ("in_progress", "completed")]
    if not anchors:
        return {}
    index, anchor, state = max(anchors, key=lambda entry: (entry[2]["state"] == "in_progress", entry[2]["at"]))
    if state["state"] == "in_progress":
        _, cursor = in_progress_window(anchor, state)
    else:
        cursor = local_minute(day["date"], state["at"])
    legs = {leg["to_activity_id"]: leg["estimate"] for leg in day.get("transfers", [])}
    delays = {}
    for activity in rows[index + 1:]:
        identity = activity["activity_id"]
        if identity in legs:
            estimate = legs[identity]
            if estimate is None or estimate.get("minutes") is None:
                break
            # 行程腿已含计划出发时的余量，按实际进度推算时只替换这部分。
            base = estimate["minutes"] - estimate.get("peak_added_min", 0)
            cursor += base + peak_extra(estimate.get("peak_extra_min", 0), cursor)
        if states.get(identity, {}).get("state", "pending") != "pending":
            continue
        start = max(activity["start"], cursor)
        delay = start - activity["start"]
        if delay >= 10:
            delays[identity] = (delay + 2) // 5 * 5
        cursor = start + activity["end"] - activity["start"]
    return delays


def affected_activities(day, events, states, now):
    result = []
    projected = projected_delays(day, states, now)
    events_by_activity = defaultdict(list)
    for event in events:
        events_by_activity[event.activity_id].append(event)
    latest_actual_at = None
    for activity in day["activities"]:
        identity = activity["activity_id"]
        state = states.get(identity, activity_progress([]))["state"]
        if state == "skipped":
            result.append({"activity_id": identity, "reason": "skipped"})
        if state == "pending":
            start = planned_start(day, activity)
            if activity["kind"] == "session" and start < now:
                result.append({"activity_id": identity, "reason": "session_time_passed"})
            elif activity["kind"] != "session" and start + timedelta(minutes=activity["end"] - activity["start"]) < now:
                result.append({"activity_id": identity, "reason": "time_passed"})
            if identity in projected:
                result.append({"activity_id": identity, "reason": "projected_late", "minutes": projected[identity]})
            elif latest_actual_at is not None and start < latest_actual_at:
                result.append({"activity_id": identity, "reason": "previous_ran_late"})
        for kind, at in effective_events(events_by_activity[identity]):
            if kind in {"completed", "arrived"} and (latest_actual_at is None or at > latest_actual_at):
                latest_actual_at = at
    return list({(row["activity_id"], row["reason"]): row for row in result}.values())


def itinerary_view(session, trip_id, owner, now, version_no=None):
    trip = get_trip(session, trip_id, owner)
    versions = list(session.scalars(select(ItineraryVersion).where(ItineraryVersion.trip_id == trip_id)
                                   .order_by(ItineraryVersion.version_no)))
    version = next((row for row in versions if row.version_no == version_no), None) if version_no is not None else next(
        (row for row in versions if row.itinerary_version_id == trip.current_itinerary_version_id), None)
    if version is None:
        raise ItineraryError(404, "itinerary_not_found")
    events = events_for_trip(session, trip_id)
    states = progress_by_activity(events, include_started_at=True)
    snapshot = session.get(PlanningInputSnapshot, version.input_snapshot_id)
    frozen = frozen_meal_content(version.content, snapshot.fact_snapshot)
    days = deepcopy(frozen.get("days") or [frozen["day"]])
    for day in days:
        for activity in day["activities"]:
            activity["progress"] = {key: value for key, value in states.get(activity["activity_id"], activity_progress([])).items()
                                    if key != "started_at"}
    day = days[0]
    content = {key: deepcopy(value) for key, value in frozen.items() if key not in ("day", "days")}
    is_current = version.itinerary_version_id == trip.current_itinerary_version_id
    affected = [mark for day in days for mark in affected_activities(day, events, states, now)]
    if is_current:
        affected.extend(withdrawn_activities(session, days, states))
    if is_current and "costs" in content:
        content.update(live_plan_expenses(session, trip, content["costs"], snapshot, version.created_at, days))
    return {
        "itinerary_version_id": version.itinerary_version_id, "version_no": version.version_no,
        "source_candidate_id": version.source_candidate_id,
        "lifecycle": trip.lifecycle, "progress_version": trip.progress_version, "created_at": version.created_at,
        "day": day["activities"], "date": day["date"], "transfers": day["transfers"],
        **content, "days": days,
        "affected": affected,
        "versions": [{"itinerary_version_id": row.itinerary_version_id, "version_no": row.version_no,
                      "created_at": row.created_at} for row in versions],
    }
