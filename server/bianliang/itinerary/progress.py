from collections import defaultdict
from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ItineraryVersion, ProgressEvent
from bianliang.itinerary.schemas import ProgressWrite
from bianliang.jobs.service import invalidate_stale_jobs
from bianliang.workspace.service import get_trip

TRANSITIONS = {
    "pending": {"arrived": "arrived", "started": "in_progress", "completed": "completed", "skipped": "skipped"},
    "arrived": {"started": "in_progress", "completed": "completed", "skipped": "skipped"},
    "in_progress": {"completed": "completed", "skipped": "skipped"},
}


def events_for_trip(session, trip_id):
    return list(session.scalars(select(ProgressEvent).where(ProgressEvent.trip_id == trip_id)
                               .order_by(ProgressEvent.recorded_at, ProgressEvent.event_id)))


def effective_events(events):
    roots, effective = {}, {}
    for event in events:
        if event.kind != "correction":
            roots[event.event_id] = event.event_id
            effective[event.event_id] = (event.kind, event.occurred_at)
        else:
            root = roots.get(event.corrects_event_id)
            if root is None:
                raise ItineraryError(422, "progress_transition_invalid", reason="correction_target_invalid")
            roots[event.event_id] = root
            effective[root] = (event.corrected_kind, event.occurred_at)
    return list(effective.values())


def activity_progress(events, *, include_started_at=False):
    state, at = "pending", None
    effective = effective_events(events)
    for kind, occurred_at in effective:
        if kind == "void":
            continue
        target = TRANSITIONS.get(state, {}).get(kind)
        if target is None:
            raise ItineraryError(422, "progress_transition_invalid", state=state, event_kind=kind)
        state, at = target, occurred_at
    result = {"state": state, "at": at, "last_event_id": events[-1].event_id if events else None}
    if include_started_at and state in ("in_progress", "completed"):
        started_at = min((occurred_at for kind, occurred_at in effective if kind in ("arrived", "started")), default=None)
        if started_at is not None:
            result["started_at"] = started_at
    return result


def progress_by_activity(events, *, include_started_at=False):
    grouped = defaultdict(list)
    for event in events:
        grouped[event.activity_id].append(event)
    return {identity: activity_progress(rows, include_started_at=include_started_at) for identity, rows in grouped.items()}


def local_minute(day, at):
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    local = at.astimezone(ZoneInfo("Asia/Shanghai"))
    return (local.date() - datetime.fromisoformat(day).date()).days * 1440 + local.hour * 60 + local.minute


def in_progress_window(activity, state, extension=0):
    start = local_minute(activity["date"], state["started_at"])
    end = max(activity["end"], start + activity["end"] - activity["start"]) + extension
    return start, end


def known_activity(session, trip_id, activity_id):
    return any(row["activity_id"] == activity_id
               for content in session.scalars(select(ItineraryVersion.content).where(ItineraryVersion.trip_id == trip_id))
               for day in content.get("days") or [content["day"]] for row in day["activities"])


def record(session: Session, trip_id: UUID, owner: str, body: ProgressWrite) -> tuple[ProgressEvent, bool]:
    trip = get_trip(session, trip_id, owner, lock=True)
    existing = session.scalar(select(ProgressEvent).where(
        ProgressEvent.trip_id == trip_id, ProgressEvent.idempotency_key == body.idempotency_key,
    ))
    if existing is not None:
        return existing, False
    if trip.lifecycle != "in_progress":
        raise ItineraryError(409, "trip_not_in_progress")
    if not known_activity(session, trip_id, body.activity_id):
        raise ItineraryError(422, "unknown_activity")
    if trip.progress_version != body.expected_progress_version:
        raise ItineraryError(409, "progress_version_conflict", kind="version_conflict", current_progress_version=trip.progress_version)
    events = [event for event in events_for_trip(session, trip_id) if event.activity_id == body.activity_id]
    if body.kind == "correction" and body.corrects_event_id not in {event.event_id for event in events}:
        raise ItineraryError(422, "progress_transition_invalid", reason="correction_target_invalid")
    event = ProgressEvent(event_id=uuid4(), trip_id=trip_id,
                          **body.model_dump(exclude={"expected_progress_version", "provenance"}),
                          provenance=body.provenance.model_dump(mode="json"))
    activity_progress([*events, event])
    session.add(event)
    trip.progress_version += 1
    session.flush()
    invalidate_stale_jobs(session, trip_id, "progress_changed")
    return event, True
