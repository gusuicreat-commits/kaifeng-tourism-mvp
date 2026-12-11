from datetime import date, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs import schemas, service as jobs
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import ACTIVE
from bianliang.planning.meals import authorized_meals
from bianliang.planning.multiday import trip_dates
from bianliang.planning.prepare import value
from bianliang.planning.replan import base_days, before_departure, open_start_before_departure
from bianliang.requirements.defaults import daily_window, effective_value
from bianliang.requirements.service import current_document


def formal_base(session, trip):
    if trip.current_itinerary_version_id and trip.lifecycle in ("confirmed", "in_progress"):
        return session.get(ItineraryVersion, trip.current_itinerary_version_id)
    return None


def pending_scope(session, trip, *, cancelled_free_days=()):
    job = session.scalar(select(PlanningJob).join(PlanningInputSnapshot).where(
        PlanningJob.trip_id == trip.trip_id, PlanningJob.kind.in_(("replan", "alternative", "resume_after_facts")),
        PlanningInputSnapshot.base_itinerary_version_id == trip.current_itinerary_version_id,
    ).order_by(PlanningJob.created_at.desc(), PlanningJob.job_id.desc()).limit(1))
    if job and (job.status in ACTIVE | {"succeeded"} or job.invalidated_reason in ("inputs_changed", "lodging_changed")):
        if cancelled_free_days and only_reversed_free_days(session, trip, job, cancelled_free_days):
            return {}
        return job.scope
    return {}


def changed_keys(before, after):
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}


def added_free_days(before, after):
    return set(value(after, "free_days", [])) - set(value(before, "free_days", [])) if before is not None else set()


def requirement_changed(previous, current):
    return any(previous[key] != current[key] for key in ("state", "value", "strength"))


def only_reversed_free_days(session, trip, job, cancelled):
    scope = job.scope
    if (job.kind != "replan" or not scope.get("input_changes")
            or any(scope.get(field) for field in ("walking", "full_trip", "overnight_nights", "stay_extensions"))):
        return False
    source = session.get(PlanningInputSnapshot, job.input_snapshot_id)
    base = session.get(ItineraryVersion, trip.current_itinerary_version_id)
    original = session.get(PlanningInputSnapshot, base.input_snapshot_id)
    if (source.interest_snapshot_id != original.interest_snapshot_id or source.lodging_revision != original.lodging_revision):
        return False
    before, after = original.requirement_document, source.requirement_document
    added = added_free_days(before, after)
    return bool(added and added <= cancelled and not any(
        requirement_changed(before[field], after[field]) for field in changed_keys(before, after) - {"free_days"}
    ))


def planned_start_anchor(document, base, now):
    today = str(now.date())
    original = next((day for day in base_days({"base": base.content}) if day["date"] == today), None)
    # 原行程从首个景点开始、出发前刚把起点改成具体地点时，用新起点
    point = original and (original["start"] or value(document, "start_point"))
    if point and before_departure(document, now) and (point.get("place_id") or point.get("lat") is not None):
        return {**{key: point[key] for key in ("place_id", "label", "lat", "lon", "coordinate_system") if key in point},
                "time": daily_window(document, today)["start"]}
    return None


def scheduled_dates(base, item_id):
    if base is None:
        return set()
    return {day["date"] for day in base_days({"base": base.content}) for row in day["activities"]
            if item_id in row.get("satisfies_items", []) or item_id == row.get("item_id")}


def requirement_dates(before, after, dates, now, *, base=None):
    affected, global_change = set(), False
    for field in changed_keys(before, after):
        previous, current = before[field], after[field]
        if not requirement_changed(previous, current):
            continue
        old, new = value(before, field) or {}, value(after, field) or {}
        if field == "day_windows":
            old, new = effective_value(before, field), effective_value(after, field)
            if old["default"] == new["default"]:
                affected.update(changed_keys(old.get("overrides", {}), new.get("overrides", {})))
            else:
                global_change = True
        elif field == "free_days":
            affected.update(set(old) ^ set(new))
            if set(new) - set(old):
                today = str(now.date())
                affected.update(day for day in dates if day > today or (day == today and before_departure(before, now)))
        elif field == "meal_authorizations":
            for day in dates:
                previous_meals, current_meals = ({meal["meal"]: meal for meal in authorized_meals(document, day)}
                                                 for document in (before, after))
                if previous_meals != current_meals:
                    affected.add(day)
        elif field == "visit_durations":
            for item_id in changed_keys(old, new):
                days = scheduled_dates(base, item_id)
                assigned = (value(after, "day_assignments") or {}).get(item_id)
                if assigned:
                    days.add(assigned)
                affected.update(days)
                global_change |= not days
        elif field in ("day_assignments", "session_preferences"):
            for key in changed_keys(old, new):
                if field == "day_assignments":
                    affected.update(scheduled_dates(base, key))
                references = [(row.get("date") if isinstance(row, dict) else row) for row in (old.get(key), new.get(key)) if row]
                affected.update(day for day in references if day)
                global_change |= not references or any(day is None for day in references)
            if previous["strength"] != current["strength"] or (not old and not new):
                global_change = True
        elif field == "start_point":
            affected.update(dates[:1])
        elif field == "end_point":
            affected.update(dates[-1:])
        else:
            global_change = True
    return affected, global_change


def interest_dates(base, before, after, trip_day_keys):
    old, new = ({row["item_id"]: row for row in (snapshot.entries if snapshot else [])} for snapshot in (before, after))
    affected, global_change = set(), False
    for identity in changed_keys(old, new):
        original, updated = old.get(identity, {}), new.get(identity, {})
        if all(original.get(field) == updated.get(field) for field in ("priority", "rank")) and preference(original) == preference(updated):
            continue
        scheduled = scheduled_dates(base, identity)
        timings = [preference(row, trip_day_keys[0]) for row in (original, updated)]
        dates = {timing["date"] for timing in timings if timing.get("date") in trip_day_keys}
        if not updated:
            affected.update(scheduled or dates)
        elif dates:
            affected.update(dates | scheduled)
        elif scheduled and original and all(original.get(key) == updated.get(key) for key in ("priority", "rank")):
            affected.update(scheduled)
        else:
            global_change = True
    return affected, global_change


def preference(entry, trip_start=None):
    timing = entry.get("expression", {}).get("timing", {})
    if not isinstance(timing, dict):
        return {}
    result = {key: timing[key] for key in ("date", "trip_day", "start", "end") if timing.get(key)}
    if trip_start and "trip_day" in result and "date" not in result:
        result["date"] = str(date.fromisoformat(trip_start) + timedelta(days=result["trip_day"] - 1))
    return result


def queue_adjustment(session, trip, *, requirements_before=None, interests_before=None, lodging_dates=(),
                     overnight_nights=(), now=None, reason="inputs_changed", defer=False):
    from bianliang.workflow.replanning import current_location, current_time
    from bianliang.workspace.models import InterestSnapshot

    base = formal_base(session, trip)
    document = current_document(session, trip) if base else None
    cancelled = added_free_days(document, requirements_before) if requirements_before is not None else set()
    prior = pending_scope(session, trip, cancelled_free_days=cancelled) if base else {}
    jobs.invalidate_stale_jobs(session, trip.trip_id, reason)
    if not base or defer:
        return None
    if not value(document, "dates"):
        return None
    now = (now or current_time()).astimezone(ZoneInfo("Asia/Shanghai"))
    dates = [str(day) for day in trip_dates(document)]
    free_days = added_free_days(requirements_before, document)
    affected, global_change = set(lodging_dates), False
    if requirements_before is not None:
        requested, global_change = requirement_dates(requirements_before, document, dates, now, base=base)
        affected.update(requested)
    if interests_before is not None:
        current = session.get(InterestSnapshot, trip.current_interest_snapshot_id)
        requested, interest_global = interest_dates(base, interests_before, current, dates)
        affected.update(requested)
        global_change |= interest_global
    if not (affected or global_change or prior.get("dates")):
        return None
    today = str(now.date())
    wanted = (set(dates) if global_change else affected) | set(prior.get("dates", []))
    selected = sorted(day for day in dates if day >= today and day in wanted)
    scope = {"dates": selected, "input_changes": True}
    needs_location = False
    notices = []
    if today in selected:
        days = base_days({"base": base.content})
        anchor = current_location(session, trip, [row for day in days for row in day["activities"]], now, notices=notices)
        open_start = open_start_before_departure(document, trip.lifecycle, now)
        if not anchor and not open_start and (trip.lifecycle == "confirmed" or free_days):
            anchor = planned_start_anchor(document, base, now)
        if anchor:
            scope["anchor"] = anchor
        elif not open_start:
            selected.remove(today)
            needs_location = True
    if not selected:
        if not needs_location:
            return None
        adjustment = {"dates": [], "needs_location": True}
        return {**adjustment, "text": adjustment_text(adjustment)}
    nights = set(overnight_nights) | set(prior.get("overnight_nights", []))
    if nights:
        scope["overnight_nights"] = sorted(night for night in nights if all(day in selected for day in (
            night, str(date.fromisoformat(night) + timedelta(days=1)))))
    if prior.get("walking"):
        scope["walking"] = prior["walking"]
        scope["walking_dates"] = sorted(set(selected) & set(prior.get("walking_dates", prior["dates"])))
    if prior.get("full_trip"):
        scope["full_trip"] = True
    try:
        with session.begin_nested():
            job, created = jobs.create_job(session, trip.trip_id, trip.owner_ref, schemas.CreateJob(
                kind="replan", scope=scope, idempotency_key=str(uuid4())),
                accepted_adjustment=bool(trip.current_interest_snapshot_id), now=now)
    except JobError as error:
        return {"detail": error.body["detail"]}
    receipt = adjustment_receipt(job, created, dates[0], global_change, needs_location=needs_location, free_days=free_days)
    if notices:
        receipt["text"] += "\n" + "\n".join(notices)
    return receipt


def adjustment_receipt(job, created, start_date, global_change=False, *, needs_location=False, free_days=()):
    adjustment = {"job_id": str(job.job_id), "created": created, "dates": job.scope["dates"],
                  "start_date": start_date, "global_change": global_change, "needs_location": needs_location}
    if free_days:
        adjustment["free_days"] = sorted(free_days)
    return {**adjustment, "text": adjustment_text(adjustment)}


def adjustment_text(adjustment):
    dates = "、".join(day[5:] for day in adjustment["dates"])
    scope = "新条件影响全部剩余日期。" if adjustment.get("global_change") else ""
    queued = f"已按新条件重新安排 {dates}，结果生成后请查看并确认。" if dates else ""
    if dates and adjustment.get("free_days"):
        start = date.fromisoformat(adjustment["start_date"])
        days = "、".join(f"第{'一二三'[(date.fromisoformat(day) - start).days]}天" for day in adjustment["free_days"])
        queued = f"已把{days}设为自由活动，并重新安排 {dates}。结果生成后请查看并确认。"
    location = "要调整今天剩余行程，请告诉小汴梁你现在在哪里。" if adjustment.get("needs_location") else ""
    return scope + queued + location
