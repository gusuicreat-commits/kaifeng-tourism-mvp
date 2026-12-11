from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from bianliang.itinerary.models import ItineraryVersion
from bianliang.itinerary.progress import events_for_trip, progress_by_activity
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.errors import JobError
from bianliang.planning.prepare import value
from bianliang.planning.multiday import trip_dates
from bianliang.planning.input_adjustments import (
    added_free_days, adjustment_receipt, interest_dates, pending_scope, planned_start_anchor, requirement_dates,
)
from bianliang.planning.replan import Anchor, open_start_before_departure, preserved, validate_extensions, validate_scope
from bianliang.requirements.models import Question
from bianliang.requirements import service as requirements
from bianliang.requirements.defaults import effective_value
from bianliang.workspace.models import InterestSnapshot
from bianliang.workflow.budget import quoted
from bianliang.time_words import resolve_date_words
from bianliang.workflow.state import version_refs


def current_time():
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def local_time(now=None):
    return (now or current_time()).astimezone(ZoneInfo("Asia/Shanghai"))


def full_replan(text):
    pattern = r"(?:整趟|全程|整套).{0,8}(?:重新|重排|重做)|(?:重新规划|重排).{0,4}(?:整趟|全程)|换一套(?:行程|方案)"
    return any(re.search(pattern, part) and not re.search(r"不(?:要|用|必)|别", part)
               for part in re.split(r"[，。；,;]", text))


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
    before = effective_value(document, "day_windows")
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
    purpose = "replan_location" if field == "start_point" else "replan_dates"
    for previous in requirements.list_questions(session, trip.trip_id):
        if previous.conversation_ref == conversation_id and previous.card.get("purpose") == purpose:
            previous.status = "cancelled"
    question = Question(trip_id=trip.trip_id, conversation_ref=conversation_id, fields=[field],
                        asked_at_revision=trip.requirement_revision,
                        card={"title": title, "purpose": purpose, "replan_request": request.model_dump(),
                              "source_text": text, "source_turn_id": str(turn_id), "expected_versions": version_refs(trip)})
    session.add(question)
    session.flush()
    applied.append({"kind": "question", "question_id": str(question.question_id)})


def completed_place(rows, states, now):
    latest = max(((identity, state) for identity, state in states.items()
                  if state["at"] and state["at"].astimezone(now.tzinfo).date() == now.date()),
                 key=lambda entry: entry[1]["at"], default=None)
    if not latest or latest[1]["state"] != "completed" or not timedelta(0) <= now - latest[1]["at"] <= timedelta(hours=1):
        return None
    place = next((row.get("place") for row in rows if row["activity_id"] == latest[0] and row["date"] == str(now.date())), None)
    if place and place.get("lat") is not None and place.get("lon") is not None:
        return place
    return None


def current_location(session, trip, rows, now, *, notices=None):
    events = events_for_trip(session, trip.trip_id)
    states = progress_by_activity(events)
    active = next((row for row in rows if row["date"] == str(now.date())
                   and states.get(row["activity_id"], {}).get("state") == "in_progress"), None)
    latest_completion = max((state["at"] for state in states.values() if state["state"] == "completed"
                             and state["at"].astimezone(now.tzinfo).date() == now.date()), default=None)
    latest = next((row.location for row in reversed(events) if row.location and row.kind != "skipped"
                   and row.corrected_kind not in ("skipped", "void")
                   and timedelta(0) <= now - row.occurred_at <= timedelta(minutes=15)
                   and (latest_completion is None or row.occurred_at >= latest_completion)), None)
    completed = completed_place(rows, states, now) if active is None and latest is None else None
    for location in (active.get("place") if active else None, latest, completed):
        if not isinstance(location, dict):
            continue
        allowed = ("place_id", "lat", "lon", "coordinate_system", "label")
        try:
            anchor = Anchor.model_validate({**{key: val for key, val in location.items() if key in allowed},
                                            "time": now.strftime("%H:%M")}).model_dump(mode="json")
        except ValueError:
            continue
        if completed is not None and notices is not None:
            notices.append(f"按刚完成的{anchor['label']}作为当前位置。")
        return anchor
    return None


def timing_notices(session, job):
    context = session.get(PlanningInputSnapshot, job.input_snapshot_id).context["replan"]
    originals = {row["activity_id"]: row for day in context["base"].get("days") or [context["base"]["day"]]
                 for row in day["activities"]}
    notices = []
    for row in preserved(context):
        original = originals[row["activity_id"]]
        if (row["start"], row["end"]) == (original["start"], original["end"]):
            continue
        start, end = (f"{minute // 60:02}:{minute % 60:02}" for minute in (row["start"], row["end"]))
        follow_up = "，后面的安排将按新的结束时间重排" if row["end"] > original["end"] else ""
        notices.append(f"{row['title']} {start} 开始，预计 {end} 结束{follow_up}。")
    return notices


def apply_replan(session, trip, owner, conversation_id, turn_id, text, request, context, tool_calls, applied, rejected,
                 *, now=None, location_override=None, requirements_before=None, interests_before=None):
    now = local_time(now)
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
        if not value(document, "dates"):
            raise JobError(422, "invalid_scope")
        cancelled = added_free_days(document, requirements_before) if requirements_before is not None else set()
        prior = pending_scope(session, trip, cancelled_free_days=cancelled)
        trip_day_keys = [str(day) for day in trip_dates(document)]
        free_days = added_free_days(requirements_before, document)
        affected, global_change = (requirement_dates(requirements_before, document, trip_day_keys, now, base=base)
                                   if requirements_before is not None else (set(), False))
        if interests_before is not None:
            current = session.get(InterestSnapshot, trip.current_interest_snapshot_id)
            interest_affected, interest_global = interest_dates(base, interests_before, current, trip_day_keys)
            affected.update(interest_affected)
            global_change |= interest_global
        remaining = {day for day in trip_day_keys if day >= str(now.date())}
        affected = remaining if global_change else affected & remaining
        pending = set(prior.get("dates", [])) & remaining
        full = full_replan(text)
        page_context = context.get("page_context")
        dates = resolve_dates(request, document, now.date(), page_context, extension_activity)
        references = resolve_date_words(text, value(document, "dates"), now.date())
        if full:
            dates = sorted(remaining)
        elif (pending or affected) and not (references or request.walking or extension or location_override):
            dates = sorted(pending | affected)
        elif not (request.dates or request.day_refs or extension):
            dates = list(references) or dates or [day for day in prior.get("dates", []) if day >= str(now.date())]
            if not dates and len(trip_dates(document)) == 1 and not request.walking:
                dates = [str(trip_dates(document)[0])]
        if not dates:
            ask_replan_question(session, trip, conversation_id, turn_id, text, "dates", "要重新安排哪几天？", request, applied)
            return
        scope = {"dates": dates, **({"walking": request.walking} if request.walking else {})}
        if full:
            scope["full_trip"] = True
        if prior.get("input_changes") or affected - set(dates) or (affected and pending - set(dates)) or (interests_before is not None and affected):
            if len(set(dates)) != len(dates):
                raise JobError(422, "invalid_scope")
            walking_dates = set(dates) if request.walking else set()
            if prior.get("walking"):
                walking_dates.update(prior.get("walking_dates", prior["dates"]))
            dates = sorted(set(dates) | affected | pending)
            scope.update(dates=dates, input_changes=True)
            if prior.get("overnight_nights"):
                scope["overnight_nights"] = [night for night in prior["overnight_nights"] if night >= str(now.date())]
            if request.walking or prior.get("walking"):
                scope.update(walking="reduce", walking_dates=sorted(walking_dates & set(dates)))
        if extension:
            validate_extensions(rows, progress_by_activity(events_for_trip(session, trip.trip_id)), scope, [extension.model_dump()])
        notices = []
        if str(now.date()) in dates:
            location = ({**location_override, "time": now.strftime("%H:%M")} if location_override
                        else current_location(session, trip, rows, now, notices=notices))
            open_start = open_start_before_departure(document, trip.lifecycle, now)
            if not location and not open_start and free_days:
                location = planned_start_anchor(document, base, now)
            if location:
                scope["anchor"] = location
            elif not open_start:
                # Validate dates before asking for a location that would not make the request valid.
                validate_scope({**scope, "anchor": {"time": now.strftime("%H:%M"), "place_id": "pending"}},
                               document, lifecycle=trip.lifecycle, now=now)
                request = request.model_copy(update={"dates": dates, "day_refs": []})
                ask_replan_question(session, trip, conversation_id, turn_id, text, "start_point", "你现在在哪里？", request, applied)
                return
        with session.begin_nested():
            job, created = jobs.create_job(session, trip.trip_id, owner, schemas.CreateJob(
                kind="replan", scope=scope, stay_extensions=[extension] if extension else [], idempotency_key=str(turn_id)),
                accepted_adjustment=bool(prior.get("input_changes") or affected), now=now)
        if location_override and str(now.date()) in dates:
            notices.append(f"已按你在{scope['anchor']['label']}重新安排今天后面的行程。")
        notices.extend(timing_notices(session, job))
        applied.append({"kind": "replan", **adjustment_receipt(job, created, trip_day_keys[0], global_change, free_days=free_days),
                        "notices": notices})
    except (JobError, ValueError) as error:
        rejected.append({"kind": "replan_request", **(error.body if isinstance(error, JobError) else {"detail": "invalid_scope"})})
