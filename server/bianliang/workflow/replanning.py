from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.progress import events_for_trip, progress_by_activity
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.errors import JobError
from bianliang.planning.prepare import value
from bianliang.planning.replan import Anchor, validate_extensions, validate_scope
from bianliang.requirements import service as requirements
from bianliang.workflow.budget import quoted
from bianliang.workflow.state import version_refs


def current_time():
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def activity_ids(value):
    if isinstance(value, list):
        return set().union(*(activity_ids(row) for row in value)) if value else set()
    if isinstance(value, dict):
        return ({value["activity_id"]} if isinstance(value.get("activity_id"), str) else set()) | activity_ids(list(value.values()))
    return set()


def resolve_dates(request, document, today, page_context, extension_activity):
    start = date.fromisoformat(value(document, "dates")["start_date"])
    if request.dates:
        return request.dates
    if request.day_refs:
        return [str(today if ref == "today" else today + timedelta(days=1) if ref == "tomorrow"
                    else start + timedelta(days=int(ref.split(":")[1]) - 1)) for ref in request.day_refs]
    if extension_activity:
        return [extension_activity["date"]]
    return [page_context["date"]] if page_context and page_context.get("date") else []


def filter_time_changes(session, trip, request, changes, context, now, rejected):
    if trip.current_itinerary_version_id is None or not any(row["field"] == "day_windows" for row in changes):
        return changes
    document = requirements.current_document(session, trip)
    dates = resolve_dates(request, document, (now or current_time()).astimezone(ZoneInfo("Asia/Shanghai")).date(), context.get("page_context"), None)
    before = value(document, "day_windows")
    accepted = []
    for change in changes:
        if change["field"] == "day_windows":
            after = change.get("value")
            if (not dates or change["state"] != "value" or before["default"] != after["default"]
                    or any(before.get("overrides", {}).get(day) != after.get("overrides", {}).get(day)
                           for day in before.get("overrides", {}).keys() | after.get("overrides", {}).keys() if day not in dates)):
                rejected.append({"kind": "requirement_changes", "field": "day_windows", "reason": "day_windows_outside_scope"})
                continue
        accepted.append(change)
    return accepted


def ask_replan_question(session, trip, conversation_id, turn_id, text, field, title, request, applied):
    for previous in requirements.list_questions(session, trip.trip_id):
        if previous.fields == [field]:
            previous.status, previous.superseded_by_revision = "superseded", trip.requirement_revision
    question = requirements.ask_question(session, trip.trip_id, [field],
        {"title": title, "purpose": "replan_location" if field == "start_point" else "replan_dates",
         "replan_request": request.model_dump(), "source_text": text, "source_turn_id": str(turn_id),
         "expected_versions": version_refs(trip)}, reask=True)
    question.conversation_ref = conversation_id
    applied.append({"kind": "question", "question_id": str(question.question_id)})


def current_location(session, trip, rows, now):
    events = events_for_trip(session, trip.trip_id)
    states = progress_by_activity(events)
    active = next((row for row in rows if row["date"] == str(now.date())
                   and states.get(row["activity_id"], {}).get("state") == "in_progress"), None)
    latest = next((row.location for row in reversed(events) if row.location), None)
    for location in (active.get("place") if active else None, latest):
        if not isinstance(location, dict):
            continue
        allowed = ("place_id", "lat", "lon", "coordinate_system", "label")
        try:
            return Anchor.model_validate({**{key: val for key, val in location.items() if key in allowed}, "time": now.strftime("%H:%M")}).model_dump(mode="json")
        except ValueError:
            continue
    return None


def apply_replan(session, trip, owner, conversation_id, turn_id, text, request, context, tool_calls, applied, rejected, *, now=None, location_override=None):
    now = (now or current_time()).astimezone(ZoneInfo("Asia/Shanghai"))
    try:
        if trip.current_itinerary_version_id is None:
            raise JobError(422, "no_itinerary")
        if not quoted(request.quote, text) or (request.stay_extension and not quoted(request.stay_extension.quote, text)):
            raise JobError(422, "quote_not_in_message")
        base = session.get(ItineraryVersion, trip.current_itinerary_version_id)
        rows = [row for day in base.content.get("days") or [base.content["day"]] for row in day["activities"]]
        extension = request.stay_extension
        extension_activity = next((row for row in rows if extension and row["activity_id"] == extension.activity_id), None)
        grounded = activity_ids(context.get("formal"))
        for call in tool_calls:
            if call["status"] in ("ok", "partial"):
                grounded |= activity_ids(call["result"].get("data"))
        if extension and (extension_activity is None or extension.activity_id not in grounded):
            raise JobError(422, "activity_not_grounded")
        document = requirements.current_document(session, trip)
        dates = resolve_dates(request, document, now.date(), context.get("page_context"), extension_activity)
        if not dates:
            ask_replan_question(session, trip, conversation_id, turn_id, text, "dates", "要重新安排哪几天？", request, applied)
            return
        scope = {"dates": dates, **({"walking": request.walking} if request.walking else {})}
        if extension:
            validate_extensions(rows, progress_by_activity(events_for_trip(session, trip.trip_id)), scope, [extension.model_dump()])
        if str(now.date()) in dates:
            location = ({**location_override, "time": now.strftime("%H:%M")} if location_override
                        else current_location(session, trip, rows, now))
            if not location:
                # Validate dates before asking for a location that would not make the request valid.
                validate_scope({**scope, "anchor": {"time": now.strftime("%H:%M"), "place_id": "pending"}}, document, today=now.date())
                request = request.model_copy(update={"dates": dates, "day_refs": []})
                ask_replan_question(session, trip, conversation_id, turn_id, text, "start_point", "你现在在哪里？", request, applied)
                return
            scope["anchor"] = location
        with session.begin_nested():
            job, created = jobs.create_job(session, trip.trip_id, owner, schemas.CreateJob(
                kind="replan", scope=scope, stay_extensions=[extension] if extension else [], idempotency_key=str(turn_id)), today=now.date())
        applied.append({"kind": "replan", "job_id": str(job.job_id), "created": created,
                        "dates": job.scope["dates"], "start_date": value(document, "dates")["start_date"]})
    except (JobError, ValueError) as error:
        rejected.append({"kind": "replan_request", **(error.body if isinstance(error, JobError) else {"detail": "invalid_scope"})})
