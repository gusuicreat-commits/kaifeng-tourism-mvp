from copy import deepcopy
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from bianliang.content.diet import DishDiet
from bianliang.planning.facts import Facts
from bianliang.itinerary.progress import in_progress_window, local_minute
from bianliang.jobs.errors import JobError
from bianliang.planning.identity import (
    distinguish_duplicate_ids, explicit_rest_slot, is_default_rest_id, previous_activity_ids, revised_id,
)
from bianliang.planning.meal_rankings import dish_identity
from bianliang.planning.meals import authorized_meals, frozen_meal_content
from bianliang.requirements.defaults import daily_window, effective_value, window_for_day
from bianliang.requirements.fields import CalendarDate, ClockTime, Endpoint, ValueModel
from bianliang.planning.prepare import clock_minute, value
from bianliang.providers.coordinates import gcj02_point
from bianliang.planner.contract import StayExtension


def local_today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def before_departure(document, now):
    start = daily_window(document, now.date())["start"]
    return bool(start and now.strftime("%H:%M") <= start)


def open_start_before_departure(document, lifecycle, now):
    return (lifecycle == "confirmed" and document.get("start_point", {}).get("state") == "unlimited"
            and value(document, "dates", {}).get("start_date") == str(now.date()) and before_departure(document, now))


class Anchor(Endpoint):
    time: ClockTime
    label: str = "当前位置"
    coordinate_system: Literal["gcj02", "wgs84", "unknown"] = "unknown"

    @model_validator(mode="after")
    def resolved(self):
        if not self.place_id and (self.lat is None or self.lon is None or self.coordinate_system not in ("gcj02", "wgs84")):
            raise ValueError("anchor_location_required")
        return self


class Scope(ValueModel):
    dates: list[CalendarDate] = Field(min_length=1, max_length=3)
    anchor: Anchor | None = None
    walking: Literal["reduce"] | None = None
    walking_dates: list[CalendarDate] | None = Field(default=None, max_length=3)
    stay_extensions: list[StayExtension] = Field(default_factory=list, max_length=1)
    input_changes: bool = False
    full_trip: bool = False
    overnight_nights: list[CalendarDate] = Field(default_factory=list, max_length=2)


def validate_scope(raw, document, *, lifecycle=None, today=None, now=None):
    try:
        scope = Scope.model_validate(raw)
    except ValidationError as error:
        raise JobError(422, "invalid_scope", fields=[list(row["loc"]) for row in error.errors()]) from error
    dates = sorted(set(scope.dates))
    today = today or (now.date() if now else local_today())
    allowed = value(document, "dates")
    if (len(dates) != len(scope.dates) or any(day < today or not allowed["start_date"] <= str(day) <= allowed["end_date"] for day in dates)
            or (not scope.input_changes and any(right != left + timedelta(days=1) for left, right in zip(dates, dates[1:])))
            or any(night not in dates or night + timedelta(days=1) not in dates for night in scope.overnight_nights)
            or (scope.walking_dates is not None and (not scope.walking or not set(scope.walking_dates) <= set(dates)))):
        raise JobError(422, "invalid_scope")
    if today in dates and scope.anchor is None:
        now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
        if now.date() != today or not open_start_before_departure(document, lifecycle, now):
            raise JobError(422, "anchor_required", fields=["scope.anchor.time", "scope.anchor.place_id or lat/lon+coordinate_system"])
    return {"dates": [str(day) for day in dates], **({"anchor": scope.anchor.model_dump(mode="json")} if scope.anchor else {}),
            **({"walking": scope.walking} if scope.walking else {}),
            **({"walking_dates": sorted(set(map(str, scope.walking_dates)))} if scope.walking_dates is not None else {}),
            **({"stay_extensions": [row.model_dump() for row in scope.stay_extensions]} if scope.stay_extensions else {}),
            **({"input_changes": True} if scope.input_changes else {}), **({"full_trip": True} if scope.full_trip else {}),
            **({"overnight_nights": [str(night) for night in scope.overnight_nights]} if scope.overnight_nights else {})}


def freeze_context(session, trip, scope, *, today=None, now=None):
    from bianliang.itinerary.models import ItineraryVersion
    from bianliang.itinerary.progress import events_for_trip, progress_by_activity
    from bianliang.jobs.models import PlanningInputSnapshot
    from bianliang.planning.facts import json_value
    from bianliang.planning.models import CandidatePlan
    from bianliang.planning.transfers import with_transfer_overrides

    base = session.get(ItineraryVersion, trip.current_itinerary_version_id)
    states = progress_by_activity(events_for_trip(session, trip.trip_id), include_started_at=True)
    source = session.get(PlanningInputSnapshot, base.input_snapshot_id)
    candidate = session.get(CandidatePlan, base.source_candidate_id)
    preparation = deepcopy(with_transfer_overrides(source.fact_snapshot, candidate.transfer_overrides))
    for identity, stable in preparation.get("stable_ids", {}).items():
        if identity in preparation["activity_details"]:
            preparation["activity_details"][stable] = preparation["activity_details"][identity]
    extensions = scope.get("stay_extensions", [])
    activities = [row for day in base.content.get("days") or [base.content["day"]] for row in day["activities"]]
    validate_extensions(activities, states, scope, extensions)
    # 和 validate_scope 用同一个“今天”：没重排的日子从今天起才查能否接上住处。
    today = today or (now.date() if now else local_today())
    return {"base": deepcopy(base.content), "base_preparation": preparation, "stay_extensions": deepcopy(extensions),
            "base_document": deepcopy(source.requirement_document), "today": str(today),
            "states": {identity: {key: json_value(val) for key, val in state.items()} for identity, state in states.items()},
            "scope": scope}


def validate_extensions(activities, states, scope, extensions):
    pending = [row for row in activities if states.get(row["activity_id"], {}).get("state", "pending") not in ("completed", "skipped", "in_progress")]
    next_id = min(pending, key=lambda row: (row["date"], row["start"]), default={}).get("activity_id")
    for extension in extensions:
        row = next((row for row in activities if row["activity_id"] == extension["activity_id"]), None)
        if (row is None or row["date"] not in scope["dates"] or
                (states.get(row["activity_id"], {}).get("state") != "in_progress" and row["activity_id"] != next_id)):
            raise JobError(422, "invalid_stay_extension")


def base_days(context):
    base = frozen_meal_content(context["base"], context.get("base_preparation"))
    return base.get("days") or [base["day"]]


def with_retired_dates(context, document):
    dates = value(document, "dates")
    if not dates:
        return context
    retired = [day["date"] for day in base_days(context)
               if not dates["start_date"] <= day["date"] <= dates["end_date"]]
    return {**context, "retired_dates": retired}


def keep_activity(row, context):
    state = context["states"].get(row["activity_id"], {}).get("state")
    if row["date"] in context.get("retired_dates", []):
        return state in ("arrived", "in_progress", "completed", "skipped")
    return (row["date"] not in context["scope"]["dates"] or state in ("completed", "skipped", "in_progress")
            or (state == "arrived" and row.get("kind") == "rest"))


def preserved(context, *, include_completed_times=False):
    dates = context["scope"]["dates"]
    rows = [deepcopy(row) for day in base_days(context) for row in day["activities"]
            if keep_activity(row, context)]
    retained_ids = {row["activity_id"] for row in rows}
    anchor = context["scope"].get("anchor")
    extensions = {row["activity_id"]: row["minutes"] for row in context.get("stay_extensions", [])}
    for row in rows:
        state = context["states"].get(row["activity_id"], {})
        if row["date"] not in dates:
            if row["date"] in context.get("retired_dates", []) and row.get("parent_activity_id") not in retained_ids:
                row["parent_activity_id"] = None
            continue
        if include_completed_times and state.get("state") == "completed":
            started_at = state.get("started_at")
            start = local_minute(row["date"], started_at) if started_at is not None else row["start"]
            row["end"] = local_minute(row["date"], state["at"])
            row["start"] = min(start, row["end"])
            continue
        if state.get("state") != "in_progress":
            continue
        extension = extensions.get(row["activity_id"], 0)
        if "started_at" in state:
            row["start"], row["end"] = in_progress_window(row, state, extension)
        else:
            row["end"] += extension
            if anchor and row["date"] == dates[0]:
                row["end"] = max(row["end"], clock_minute(anchor["time"]))
    return rows


def covered_items(context):
    return {item for row in preserved(context)
            if context["states"].get(row["activity_id"], {}).get("state") != "skipped" for item in row["satisfies_items"]}


def basket_dishes_sold(entries, facts, dates, document):
    """篮子里的店 → 篮子里（必吃 / 想吃）它在这几天能供应、没被忌口排除的菜（与首次规划配对时同样判断）。"""
    from bianliang.content.diet import DishDiet
    from bianliang.planning.availability import available_supply
    from bianliang.planning.facts import Facts

    checked = Facts(facts)
    diet = DishDiet(document)
    catalog = facts.get("catalog", {})
    items = [(entry["item_id"], catalog.get(entry["item_id"])) for entry in entries if entry["priority"] != "backup"]
    foods = {item["food_id"]: identity for identity, item in items if item and item["item_type"] == "food"
             and not diet.excludes(checked.diet_labels(item["food_id"]))}
    stores = {item["vendor_id"]: identity for identity, item in items if item and item["item_type"] == "vendor"}
    sold = {}
    for supply in facts.get("supply", {}).values():
        if (supply["vendor_id"] in stores and supply["food_id"] in foods
                and any(available_supply(checked, supply, day) for day in dates)):
            sold.setdefault(stores[supply["vendor_id"]], set()).add(foods[supply["food_id"]])
    return sold


def alternatives_used(context, entries, paid_items=(), sold=None):
    """途中重排：原行程里用作备选的店，只要当时吃这道菜的那一站在保留部分还在（没跳过），就照旧是备选、不再排（总纲第 6 节 VA1，用户 2026-12-12 同意）。
    沿用原行程的判断，不在重排时另算；之后记了付款、或篮子里新放了别的这家也卖的菜（sold：店 → 篮子里它卖的菜）时，不再沿用。
    返回 {店: [(吃这道菜的店, 菜)]}。"""
    outcomes = {row["item_id"]: row for row in context["base"].get("interest_outcomes", [])}
    eaten = {(row["item_id"], item) for row in preserved(context)
             if row.get("item_id") and context["states"].get(row["activity_id"], {}).get("state") != "skipped"
             for item in row.get("satisfies_items") or []}
    used = {}
    for entry in entries:
        outcome = outcomes.get(entry["item_id"], {})
        pairs = outcome.get("alternative_for")
        if (entry["priority"] == "want" and entry["item_id"] not in paid_items and outcome.get("status") == "alternative_not_used"
                and pairs and all((pair["item_id"], pair["dish"]) in eaten for pair in pairs)
                and (sold or {}).get(entry["item_id"], set()) <= {pair["dish"] for pair in pairs}):
            used[entry["item_id"]] = [(pair["item_id"], pair["dish"]) for pair in pairs]
    return used


def alternative_outcome(entries, item, used):
    titles = {row["item_id"]: row.get("title") or row["item_id"] for row in entries}
    where = "、".join(dict.fromkeys(f"在{titles.get(store, store)}吃{titles.get(dish, dish)}" for store, dish in used))
    return {"status": "alternative_not_used", "reason": "alternative_not_used",
            "reason_text": f"已安排{where}，{titles.get(item, item)}作为备选不再安排。",
            "alternative_for": [{"item_id": store, "dish": dish} for store, dish in used]}


def stay_position(place):
    # 只看住在哪：同一地点改个名字不算换住处。
    if place.get("place_id"):
        return "place", place["place_id"]
    point = gcj02_point(place.get("lon"), place.get("lat"), place.get("coordinate_system"))
    return ("point", round(point[0], 5), round(point[1], 5)) if point else ("label", place.get("label"))


def changed_stays(context, overnights, *, priced=False):
    # 这晚现在住的地方和当前正式行程用的不一样（含原来没有这晚住宿），总纲第 8 节 LR1；priced 时报价或预订状态变了也算，
    # 用来重新计费、更新住宿卡。以正式行程每天实际记的住宿为准（旧版本可能和准备快照不一致），那天没记时才看准备快照。
    if "base_preparation" not in context:
        return set()
    before = {row["night_date"]: row for row in context["base_preparation"].get("overnights", [])}
    before.update({day["date"]: day["overnight"] for day in base_days(context) if day.get("overnight")})

    def changed(row):
        old = before.get(row["night_date"])
        return (old is None or stay_position(old["place"]) != stay_position(row["place"])
                or (priced and (old.get("quote") != row.get("quote") or bool(old.get("booked")) != bool(row.get("booked")))))

    return {row["night_date"] for row in overnights if changed(row)}


def lodging_mismatch(snapshot):
    # 没重排的那天接不上换过的住处（今天没给现在位置只重排了后几天等）：不能确认，请游客给出位置或把那天一起重排。
    context = snapshot.get("replan")
    today = (context or {}).get("today")
    if today is None:
        return []
    context = with_retired_dates(context, snapshot.get("document", {}))
    changed = changed_stays(context, snapshot.get("overnights", []))
    issues = []
    for day in base_days(context):
        current = day["date"]
        if current < today or current in context["scope"]["dates"] or current in context.get("retired_dates", []):
            continue
        previous = str(date.fromisoformat(current) - timedelta(days=1))
        if current in changed or (current > today and previous in changed):
            issues.append({"code": "protected_day_lodging_mismatch", "date": current})
    return issues


def daily_document(document, context, day, stays=None):
    daily = deepcopy(document)
    original = next((row for row in base_days(context) if row["date"] == str(day)), None)
    if original:
        changed = changed_stays(context, (stays or {}).values())
        old_dates = value(context.get("base_document", {}), "dates", {})
        new_dates = value(document, "dates", {})
        for field, key in (("start_point", "start"), ("end_point", "end")):
            night = str(day - timedelta(days=1)) if key == "start" else str(day)
            # 换了住处的晚上从现在的住处接上（daily_parts 已按住宿填好起终点），不沿用原行程的起终点。
            if night in context["scope"].get("overnight_nights", []) or night in changed:
                continue
            edge = "start_date" if key == "start" else "end_date"
            if old_dates.get(edge) != new_dates.get(edge) and str(day) in (old_dates.get(edge), new_dates.get(edge)):
                continue
            if str(day) == old_dates.get(edge):
                before, after = context["base_document"].get(field, {}), document.get(field, {})
                if any(before.get(key) != after.get(key) for key in ("state", "value")):
                    continue
            if original[key] is None:
                daily[field] = {"state": "unlimited", "value": None, "strength": None}
                continue
            point = {name: val for name, val in original[key].items() if name in Endpoint.model_fields}
            daily[field] = {"state": "value", "value": point, "strength": None}
    anchor = context["scope"].get("anchor")
    history = [row for row in preserved(context) if row["date"] == str(day)]
    if anchor and str(day) == context["scope"]["dates"][0]:
        windows = effective_value(daily, "day_windows")
        window = window_for_day(windows, day)
        start = clock_minute(anchor["time"])
        active = [row for row in history if context["states"].get(row["activity_id"], {}).get("state") == "in_progress"]
        start = max([start, clock_minute(window["start"]), *[row["end"] for row in active]])
        point = {key: val for key, val in anchor.items() if key != "time"}
        if active and start > clock_minute(anchor["time"]) and active[-1].get("place"):
            point = {key: val for key, val in active[-1]["place"].items() if key in Endpoint.model_fields}
        daily["start_point"] = {"state": "value", "value": point, "strength": None}
        windows.setdefault("overrides", {})[str(day)] = {**window, "start": f"{start // 60:02}:{start % 60:02}"}
        daily["day_windows"] = {**daily.get("day_windows", {}), "state": "value", "value": windows}
    satisfied = {slot for row in history if context["states"].get(row["activity_id"], {}).get("state") != "skipped"
                 if (slot := row.get("meal_need_id", next(iter(row.get("satisfies_meals", [])), None)))}
    if satisfied:
        remaining = [meal for meal in authorized_meals(daily, day) if f"meal:{day}:{meal['meal']}" not in satisfied]
        meals = [{key: row[key] for key in ("date", "meal", "window", "stay_min", "required")}
                 for row in remaining]
        substitutions = [{"date": str(day), "meal": row["meal"], "item_id": item_id}
                         for row in remaining for item_id in row["substitutions"]]
        daily["meal_authorizations"] = {"state": "value", "value": {"meals": meals, "snack_substitutions": substitutions}}
    return daily


def occupied_dining(context):
    result = []
    details = context["base_preparation"]["activity_details"]
    for row in preserved(context):
        if context["states"].get(row["activity_id"], {}).get("state") == "skipped":
            continue
        detail = details.get(row["activity_id"], {})
        dining = row.get("dining")
        if dining is None and detail.get("vendor_id"):
            dining = {"vendor_id": detail["vendor_id"], "dish_id": dish_identity(detail.get("food_id"), None)}
        if dining:
            # 早期合并站只有详情里保存完整菜品，用它补齐已确认的旧行程。
            if not dining.get("dish_ids") and detail.get("food_ids"):
                dining = {**dining, "dish_ids": [dish_identity(food_id, None) for food_id in detail["food_ids"]]}
            result.append({**dining, "date": row.get("date")})
    return result


def preserved_meals(context, new_meals):
    retained = {row["activity_id"] for row in preserved(context)
                if context["states"].get(row["activity_id"], {}).get("state") != "skipped"}
    updated = {meal["need_id"] for meal in new_meals}
    base = frozen_meal_content(context["base"], context.get("base_preparation"))
    for meal in base.get("meals", []):
        if meal["need_id"] in updated:
            continue
        if meal.get("date") and meal["date"] not in context["scope"]["dates"] and meal["date"] not in context.get("retired_dates", []):
            yield meal
            continue
        rows = [identity for identity in meal["activity_ids"] if identity in retained]
        if rows:
            yield {**meal, "activity_ids": rows}


def booked_slot(context, commitment):
    """The base itinerary's pending activity for an activity booking on a replanned day. Its time stays whatever ID the
    new candidates carry, because matching them to confirmed activities can fail when the facts change (总纲 §8). A
    booked session follows its session, as in a first plan (§2)."""
    if commitment["kind"] != "booked_activity":
        return None
    return next((row for day in base_days(context) for row in day["activities"]
                 if commitment["item_id"] in (row.get("satisfies_items") or [row["item_id"]]) and row["date"] == commitment["date"]
                 and not keep_activity(row, context)), None)


def booked_interval(context, booked):
    """The booked start and end (§8); a longer stay the traveller asked for moves the end with it."""
    extra = sum(entry["minutes"] for entry in context.get("stay_extensions", []) if entry["activity_id"] == booked["activity_id"])
    return booked["start"], booked["end"] + extra


def booked_vendor(booked):
    """The shop a booked activity was confirmed at, if any: a dish booked at one shop is not kept by another (§8). It
    is read from the confirmed row itself: another day's candidate can share its ID, and with it the details entry."""
    return (booked.get("selected_vendor") or booked.get("dining") or {}).get("vendor_id")


def planned_vendors(context):
    """原行程里每天每道菜所在的店（含已约好的）：重排筛店时一定保留，延长停留、预订都还指向这家（总纲第 6、8 节）。"""
    pinned = {}
    for day in base_days(context):
        for row in day["activities"]:
            shop = booked_vendor(row)
            if shop:
                for item in row.get("satisfies_items") or [row["item_id"]]:
                    pinned.setdefault(row["date"], {}).setdefault(item, set()).add(shop)
    return pinned


def booked_session(booked):
    """The show session a booked activity was confirmed in, if any: another session of the same show at the same
    times (another stage, say) is not the booking (§2, §8). Read from the confirmed row, as the shop is."""
    return booked.get("session_id")


def protect_and_rename(snapshot, context):
    history = preserved(context)
    historical_ids = {row["activity_id"] for row in history}
    original = [row for day in base_days(context) for row in day["activities"]]
    details = context["base_preparation"]["activity_details"]
    # A confirmed row names its own session; its ID may also stand for another day's candidate in the details.
    used_sessions = {row.get("session_id") or details.get(row["activity_id"], {}).get("session_id")
                     for row in history if row["kind"] == "session"}
    diet = DishDiet(snapshot.get("document", {}))
    facts = Facts(snapshot.get("facts", {}))

    def excluded_dining(row):
        if not row.get("dining") and row["kind"] not in ("meal", "food"):
            return False
        detail = details.get(row["activity_id"], {})
        return any(diet.excludes(facts.diet_labels(food_id)) for food_id in detail.get("food_ids") or [detail.get("food_id")])

    original = [row for row in original if not excluded_dining(row)]
    bookings = [(commitment, booked) for commitment in snapshot["commitments"] if (booked := booked_slot(context, commitment))]

    def booking(row):
        return next((booked for commitment, booked in bookings
                     if commitment["item_id"] in (row.get("satisfies_items") or [row["item_id"]])
                     and row["date"] == commitment["date"]), None)

    def not_booked(row):
        # Only what was booked keeps the booking: a show keeps its own session and its times (§4.1) and a dish stays at
        # the shop it was booked at, so another session, a session whose times changed, or another shop is not it (§8).
        booked = booking(row)
        if booked is None:
            return False
        shop, session = booked_vendor(booked), booked_session(booked)
        details = snapshot["activity_details"][row["activity_id"]]
        return ((row["kind"] == "session" and (row["fixed_start"], row["fixed_end"]) != booked_interval(context, booked))
                or (shop is not None and details.get("vendor_id") != shop)
                or (session is not None and details.get("session_id") != session))

    snapshot["activities"] = [row for row in snapshot["activities"] if not not_booked(row)
                              and snapshot["activity_details"][row["activity_id"]].get("session_id") not in used_sessions - {None}]
    mapping = previous_activity_ids(snapshot["activities"], snapshot["activity_details"], original,
                                    context["base_preparation"], historical_ids)
    stable_ids = distinguish_duplicate_ids(snapshot["activities"], snapshot["activity_details"], mapping)
    for row in snapshot["activities"]:
        row["parent_activity_id"] = mapping.get(row["parent_activity_id"], row["parent_activity_id"])
        # The booking's other candidates keep its date, item and time; the solver schedules exactly one of them.
        booked = booking(row)
        if booked and row["kind"] != "session":
            start, end = booked_interval(context, booked)
            row.update(fixed_start=start, fixed_end=end, duration_min=end - start)
        old = next((old for old in original if old["activity_id"] == stable_ids.get(row["activity_id"], row["activity_id"]) and old["date"] == row["date"]), None)
        extension = next((entry for entry in context.get("stay_extensions", [])
                          if entry["activity_id"] == stable_ids.get(row["activity_id"], row["activity_id"])), None)
        if extension and old:
            row["duration_min"] = old["end"] - old["start"] + extension["minutes"]
            row["earliest_start"] = max(row["earliest_start"], old["start"])
            row["optional"] = False
            if row["fixed_start"] is not None:
                row["fixed_end"] = row["fixed_start"] + row["duration_min"]
    refresh_rests(snapshot, context, original, history)
    snapshot["replan"] = deepcopy(context)
    snapshot["covered_items"] = sorted(covered_items(context))
    snapshot["stable_ids"] = stable_ids


def refresh_rests(snapshot, context, original, history):
    old_rests = {(row["date"], explicit_rest_slot(row["activity_id"])): row for row in original
                 if row["kind"] == "rest" and not is_default_rest_id(row["activity_id"])}
    historical_ids = {row["activity_id"] for row in history if row["kind"] == "rest"}
    extensions = {row["activity_id"]: row["minutes"] for row in context.get("stay_extensions", [])}
    rest_changed = value(context.get("base_document", {}), "rest") != value(snapshot.get("document", {}), "rest")
    rests = []
    for row in snapshot["rests"]:
        old = old_rests.get((row["date"], explicit_rest_slot(row["rest_id"])))
        if old:
            identity = old["activity_id"]
            if identity in historical_ids:
                continue
            row["rest_id"] = identity
            if not rest_changed:
                row.update(window_start=old["start"], window_end=old["end"], duration_min=old["end"] - old["start"])
            row["window_end"] += extensions.get(identity, 0)
            row["duration_min"] += extensions.get(identity, 0)
        elif row["rest_id"] in historical_ids:
            row["rest_id"] = revised_id(row["rest_id"], original)
        rests.append(row)
    if not rest_changed:
        existing_rests = {row["rest_id"] for row in rests}
        for old in old_rests.values():
            identity = old["activity_id"]
            if old["date"] in context["scope"]["dates"] and identity not in historical_ids | existing_rests:
                rests.append({"rest_id": identity, "date": old["date"], "window_start": old["start"],
                              "window_end": old["end"], "duration_min": old["end"] - old["start"]})
    snapshot["rests"] = rests


def canonical_days(snapshot, days, costs):
    mapping = snapshot.get("stable_ids", {})
    for day in days:
        for row in day["activities"]:
            row["activity_id"] = mapping.get(row["activity_id"], row["activity_id"])
            row["parent_activity_id"] = mapping.get(row.get("parent_activity_id"), row.get("parent_activity_id"))
        for leg in day["transfers"]:
            for key in ("from_activity_id", "to_activity_id"):
                leg[key] = mapping.get(leg[key], leg[key])
    for row in costs["items"]:
        if "activity_id" in row:
            row["activity_id"] = mapping.get(row["activity_id"], row["activity_id"])


def review_schedule(snapshot, schedule):
    context = snapshot.get("replan")
    if not context:
        return schedule
    history = {row["activity_id"] for row in preserved(context)}
    activities = {row["activity_id"]: row for row in snapshot["activities"]}
    mapped = []
    for row in schedule:
        row = row.model_dump(mode="json") if hasattr(row, "model_dump") else deepcopy(row)
        if row["activity_id"] in history:
            continue
        for identity, stable in snapshot.get("stable_ids", {}).items():
            if identity in activities and stable == row["activity_id"] and activities[identity]["date"] == row.get("date"):
                row["activity_id"] = identity
                break
        mapped.append(row)
    return mapped


def check_preserved(snapshot, days):
    context = snapshot.get("replan")
    if not context:
        return []
    context = with_retired_dates(context, snapshot.get("document", {}))
    by_day = {row["date"]: row for row in days}
    issues = []
    history = preserved(context, include_completed_times=True)
    stays = current_stays(context, snapshot.get("overnights", []))
    for day in base_days(context):
        if day["date"] not in context["scope"]["dates"] and by_day.get(day["date"]) != kept_day(day, context, history, stays):
            issues.append({"code": "protected_day_changed", "date": day["date"]})
    issues.extend(lodging_mismatch(snapshot))
    for expected in history:
        found = [row for day in days for row in day["activities"] if row["activity_id"] == expected["activity_id"]]
        if found != [expected]:
            issues.append({"code": "protected_activity_changed", "activity_id": expected["activity_id"]})
    return issues


def protected_day(day, context, history):
    if day["date"] not in context.get("retired_dates", []):
        return day
    rows = [row for row in history if row["date"] == day["date"]]
    if not rows:
        return None
    result = {**day, "activities": rows, "transfers": []}
    result.pop("overnight", None)
    return result


def current_stays(context, overnights):
    # 换了住处或改了报价、预订状态的晚上，住宿卡按现在定的住宿写，和费用一致。
    from bianliang.planning.lodging import planned_stay

    changed = changed_stays(context, overnights, priced=True)
    return {row["night_date"]: planned_stay(row) for row in overnights if row["night_date"] in changed}


def kept_day(day, context, history, stays):
    # 没重排的那天：路线和活动照旧，只有那晚的住宿换了或改了报价、预订状态时，住宿卡换成现在的。
    result = protected_day(day, context, history)
    if result is not None and "overnight" in result and day["date"] in stays:
        result = {**result, "overnight": stays[day["date"]]}
    return result


def merge_days(snapshot, days):
    context = snapshot.get("replan")
    if not context:
        return days
    originals = {day["date"]: day for day in base_days(context)}
    history = preserved(context, include_completed_times=True)
    stays = current_stays(context, snapshot.get("overnights", []))
    merged = {key: deepcopy(day) for key, original in originals.items()
              if (day := kept_day(original, context, history, stays)) is not None}
    last_date = value(snapshot["document"], "dates")["end_date"]
    old_last_date = value(context.get("base_document", {}), "dates", {}).get("end_date")
    changed = changed_stays(context, snapshot.get("overnights", []), priced=True)
    for day in days:
        rows = [deepcopy(row) for row in history if row["date"] == day["date"]]
        day = deepcopy(day)
        day["activities"] = sorted(rows + day["activities"], key=lambda row: (row["start"], -row["end"], row["activity_id"]))
        original = originals.get(day["date"])
        lodging_edge_changed = last_date != old_last_date and day["date"] in (last_date, old_last_date)
        if (original and not lodging_edge_changed and day["date"] not in context["scope"].get("overnight_nights", [])
                and day["date"] not in changed):
            day.pop("overnight", None)
            if "overnight" in original:
                day["overnight"] = original["overnight"]
        merged[day["date"]] = day
    return [merged[key] for key in sorted(merged)]


def diff(context, days, costs, overnights=()):
    dates = context["scope"]["dates"]
    compared_dates = set(dates) | set(context.get("retired_dates", []))
    # 范围外换了住处、重新计价的晚上也算进费用变化。
    priced = changed_stays(context, overnights, priced=True)
    states = context.get("states", {})
    before = {row["activity_id"]: row for day in base_days(context) if day["date"] in compared_dates for row in day["activities"]}
    after = {row["activity_id"]: row for day in days if day["date"] in compared_dates for row in day["activities"]}
    common = before.keys() & after.keys()
    old_costs = [row for row in context["base"]["costs"]["items"] if row.get("date") in compared_dates or row.get("night") in priced]
    new_costs = [row for row in costs["items"] if row.get("date") in compared_dates or row.get("night") in priced]
    result = {"added": sorted(after.keys() - before.keys()), "removed": sorted(before.keys() - after.keys()),
            "moved_day": [{"activity_id": key, "from": before[key]["date"], "to": after[key]["date"]}
                          for key in sorted(common) if before[key]["date"] != after[key]["date"]],
            "time_changed": [{"activity_id": key, "from": {k: before[key][k] for k in ("start", "end")},
                              "to": {k: after[key][k] for k in ("start", "end")}}
                             for key in sorted(common) if states.get(key, {}).get("state") != "completed" and any(
                                 abs(before[key][edge] - after[key][edge]) >= (
                                     1 if states.get(key, {}).get("state") == "in_progress" else 5)
                                 for edge in ("start", "end"))],
            "cost_change": cost_difference(old_costs, new_costs),
            "soft_tradeoffs": []}
    changed = set(result["added"]) | set(result["removed"]) | {row["activity_id"] for key in ("moved_day", "time_changed") for row in result[key]}
    result["activities"] = {key: {"title": (after.get(key) or before[key]).get("title", key),
                                  **{label: {field: rows[key][field] for field in ("date", "start", "end")}
                                     for label, rows in (("before", before), ("after", after)) if key in rows}}
                            for key in sorted(changed)}
    old_days = {day["date"]: day for day in base_days(context)}
    result["unchanged_dates"] = [day["date"] for day in days if day == old_days.get(day["date"])]
    result["full_trip"] = bool(context["scope"].get("full_trip"))
    result["dates"] = dates
    if context["scope"].get("walking") == "reduce":
        result["walking_change"] = walking_change(context, days)
    return result


def cost_difference(before, after):
    def unknown_items(rows):
        return Counter(tuple(row.get(key) for key in ("date", "category", "activity_id", "transfer", "night"))
                       for row in rows if not row["known"])

    old_unknown, new_unknown = unknown_items(before), unknown_items(after)
    return {"before_known": sum(row["amount_minor"] or 0 for row in before if row["known"]),
            "after_known": sum(row["amount_minor"] or 0 for row in after if row["known"]),
            "unknown_delta": new_unknown.total() - old_unknown.total(), "unknown_changed": new_unknown != old_unknown}


def walking_km(day, *, historical=()):
    from bianliang.planning.prepare import walking_distance

    total = 0
    for leg in day.get("transfers", []):
        if leg.get("to_activity_id") in historical:
            continue
        estimate = leg.get("estimate")
        if not estimate:
            return None
        distance = estimate.get("walking_m")
        if distance is None:
            distance = walking_distance(estimate.get("mode"), estimate.get("source_ref", {}))
        if distance is None:
            return None
        total += distance
    return round(total / 1000, 3)


def walking_change(context, days):
    dates = context["scope"].get("walking_dates", context["scope"]["dates"])
    historical = {identity for identity, state in context.get("states", {}).items()
                  if state["state"] in ("completed", "skipped", "in_progress")}
    before = {day["date"]: walking_km(day, historical=historical) for day in base_days(context) if day["date"] in dates}
    after = {day["date"]: walking_km(day, historical=historical) for day in days if day["date"] in dates}
    known = all(before.get(day) is not None and after.get(day) is not None for day in dates)
    old, new = (round(sum(values.values()), 3) for values in (before, after)) if known else (None, None)
    delta = round(new - old, 3) if known else None
    reduced = known and delta < 0
    return {"dates": dates, "basis": "remaining_transfer_estimates", "before_km": old, "after_km": new, "delta_km": delta,
            "reduced": reduced, "by_date": [{"date": day, "before_km": before.get(day), "after_km": after.get(day)} for day in dates],
            "text": ("步行减少" if reduced else "未能减少步行") +
                    (f"：剩余转场 {old:g} → {new:g} 公里（变化 {delta:+g} 公里）" if known else "：步行距离资料不足，公里数变化未知")}
