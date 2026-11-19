from collections import defaultdict
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bianliang.expenses.service import live_plan_expenses
from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.progress import activity_progress, effective_events, events_for_trip, progress_by_activity
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.workspace.service import get_trip


def current_time() -> datetime:
    return datetime.now(UTC)


def planned_start(day, activity):
    midnight = datetime.combine(date.fromisoformat(day["date"]), time(), ZoneInfo("Asia/Shanghai"))
    return midnight + timedelta(minutes=activity["start"])


def affected_activities(day, events, states, now):
    result = []
    events_by_activity = defaultdict(list)
    for event in events:
        events_by_activity[event.activity_id].append(event)
    latest_actual_at = None
    for activity in day["activities"]:
        identity = activity["activity_id"]
        state = states.get(identity, activity_progress([]))["state"]
        if state == "skipped":
            result.append({"activity_id": identity, "reason": "skipped"})
        if activity["kind"] == "session" and state == "pending" and planned_start(day, activity) < now:
            result.append({"activity_id": identity, "reason": "session_time_passed"})
        if state == "pending" and latest_actual_at is not None and planned_start(day, activity) < latest_actual_at:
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
    states = progress_by_activity(events)
    days = deepcopy(version.content.get("days") or [version.content["day"]])
    for day in days:
        for activity in day["activities"]:
            activity["progress"] = states.get(activity["activity_id"], activity_progress([]))
    day = days[0]
    content = {key: deepcopy(value) for key, value in version.content.items() if key not in ("day", "days")}
    if version.itinerary_version_id == trip.current_itinerary_version_id and "costs" in content:
        snapshot = session.get(PlanningInputSnapshot, version.input_snapshot_id)
        content.update(live_plan_expenses(session, trip, content["costs"], snapshot, version.created_at))
    return {
        "itinerary_version_id": version.itinerary_version_id, "version_no": version.version_no,
        "source_candidate_id": version.source_candidate_id,
        "lifecycle": trip.lifecycle, "progress_version": trip.progress_version, "created_at": version.created_at,
        "day": day["activities"], "date": day["date"], "transfers": day["transfers"],
        **content, "days": days,
        "affected": [affected for day in days for affected in affected_activities(day, events, states, now)],
        "versions": [{"itinerary_version_id": row.itinerary_version_id, "version_no": row.version_no,
                      "created_at": row.created_at} for row in versions],
    }
