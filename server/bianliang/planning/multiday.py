from copy import deepcopy
from datetime import date, timedelta
from functools import partial

from bianliang.planner.contract import Interest, PlannerInput
from bianliang.planner.meals import occupied_dish_ids
from bianliang.planner.policy import POLICY
from bianliang.planning.lodging import LODGING_MESSAGE, missing_nights
from bianliang.planning.meal_candidates import basket_dish_ids
from bianliang.planning.prepare import Preparation, value
from bianliang.planning.transfers import classify_transfer_gaps, is_open_endpoint
from bianliang.planning.weather_rules import apply_weather
from bianliang.requirements.defaults import default_assumptions


def trip_dates(document):
    dates = value(document, "dates")
    start, end = (date.fromisoformat(dates[name]) for name in ("start_date", "end_date"))
    count = (end - start).days + 1
    if not 1 <= count <= 3:
        raise ValueError("trip_must_span_one_to_three_days")
    return [start + timedelta(days=index) for index in range(count)]


def trip_gap(snapshot_id, day, field, reason, **details):
    return {"date": str(day), "field": field, "reason": reason, "kind": "user_info", "object_type": "trip",
            "object_id": snapshot_id, "requirement": "blocking", **details}


def commitment_entries(entries, commitments, facts):
    augmented = deepcopy(entries)
    for commitment in commitments:
        if commitment["kind"] not in ("booked_session", "booked_activity"):
            continue
        if not any(entry["item_id"] == commitment["item_id"] for entry in augmented):
            item = facts.get("catalog", {}).get(commitment["item_id"])
            if item:
                augmented.append({"item_id": item["item_id"], "interest_group": "play" if item["item_type"] in ("place", "program") else "eat",
                                  "priority": "must", "rank": None, "expression": {}, "commitment_only": True})
    return augmented


def daily_parts(snapshot_id, entries, document, groups, dates, nights, facts, provider, replan=None,
                model_estimates=None, show_estimates=None, report_routes=None, *, basket_dishes, occupied_dishes, planned_vendors=None,
                booked_dates, prune_vendors, skipped_vendors=frozenset()):
    parts = []
    for day_index, current in enumerate(dates, 1):
        daily = deepcopy(document)
        previous = str(current - timedelta(days=1))
        if previous in nights:
            daily["start_point"] = {"state": "value", "value": nights[previous]["place"], "strength": None}
        if str(current) in nights:
            daily["end_point"] = {"state": "value", "value": nights[str(current)]["place"], "strength": None}
        if replan:
            from bianliang.planning.replan import daily_document

            daily = daily_document(daily, replan, current, nights)
        daily_progress = partial(report_routes, day_index, len(dates)) if report_routes is not None else None
        part = Preparation(snapshot_id, entries, daily, groups, current, facts, provider, model_estimates, show_estimates,
                           planned_vendors=(planned_vendors or {}).get(str(current)), prune_vendors=prune_vendors,
                           booked_elsewhere={item for item, days in booked_dates.items() if str(current) not in days},
                           skipped_vendors=skipped_vendors).build(
            report_routes=daily_progress, basket_dishes=basket_dishes, occupied_dishes=occupied_dishes,
        )
        parts.append(part)
    return parts


def merge_parts(parts, snapshot_id, entries, document, lodging, expense_context):
    first = parts[0]
    snapshot = {**first, "input_snapshot_id": snapshot_id, "document": deepcopy(document), "entries": deepcopy(entries), "facts": {},
                "activities": [], "activity_details": {}, "locations": {}, "transfers": [], "gaps": [],
                "assumptions": default_assumptions(document), "meal_needs": [], "rests": [], "outcomes": {},
                "planner_input": None,
                "days": [part["trip_day"] for part in parts], "overnights": lodging.get("overnights", []),
                "commitments": lodging.get("commitments", []), "weather": [], "expense_context": expense_context}
    for part in parts:
        for kind, rows in part["facts"].items():
            snapshot["facts"].setdefault(kind, {}).update(rows)
        for name in ("activities", "transfers", "gaps", "meal_needs", "rests"):
            snapshot[name].extend(part[name])
        for name in ("activity_details", "locations", "outcomes"):
            snapshot[name].update(part[name])
        snapshot["assumptions"].extend({**row, "date": part["date"]} for row in part["assumptions"])
    return snapshot


def fixed_commitments(snapshot, snapshot_id):
    required_options = []
    # 一站可能同时算几项（总纲第 6 节），先汇总所有预订要去掉的活动，再给每个预订列可选活动，免得前一个预订的选项被后一个删掉。
    bookings, remove = [], set()
    for commitment in snapshot["commitments"]:
        if commitment["kind"] not in ("booked_session", "booked_activity"):
            continue
        item_id = commitment["item_id"]
        options = []
        for activity in snapshot["activities"]:
            if item_id not in activity["satisfies_items"]:
                continue
            detail = snapshot["activity_details"][activity["activity_id"]]
            match = activity["date"] == commitment["date"]
            if commitment["kind"] == "booked_session":
                match = match and detail.get("session_id") == commitment["session_id"]
            if match:
                options.append(activity["activity_id"])
            else:
                remove.add(activity["activity_id"])
        bookings.append((commitment, options))
    snapshot["activities"] = [row for row in snapshot["activities"] if row["activity_id"] not in remove]
    for commitment, options in bookings:
        item_id = commitment["item_id"]
        options = [identity for identity in options if identity not in remove]
        if options:
            required_options.append(options)
        else:
            gap = trip_gap(snapshot_id, commitment["date"], "commitments", "committed_activity_unavailable", item_id=item_id)
            gap["kind"] = "facts"
            snapshot["gaps"].append(gap)
    return required_options


def prepare_trip(snapshot_id, entries, document, groups, day, facts, provider, *, lodging, expense_context, weather,
                 replan=None, lodging_failures=None, provisional=False, model_estimates=None, show_estimates=None,
                 report_routes=None, prune_vendors: bool = True):
    all_dates = dates = trip_dates(document)
    nights = {row["night_date"]: row for row in lodging.get("overnights", [])}
    booked_dates = {}
    for booking in lodging.get("commitments", []):
        if booking["kind"] in ("booked_activity", "booked_session"):
            booked_dates.setdefault(booking["item_id"], set()).add(booking["date"])
    original_entries = entries
    occupied = []
    alternatives = {}
    if replan:
        from bianliang.planning.replan import (alternatives_used, basket_dishes_sold, covered_items, occupied_dining,
                                               with_retired_dates)

        retained_nights = set(map(str, dates[:-1]))
        replan = with_retired_dates(replan, document)
        occupied = occupied_dining(replan)
        dates = [date.fromisoformat(day) for day in replan["scope"]["dates"]]
        covered = covered_items(replan)
        from bianliang.planning.costs import paid_items

        alternatives = alternatives_used(replan, entries, paid_items(expense_context), basket_dishes_sold(entries, facts, dates, document))
        entries = [entry for entry in entries if entry["item_id"] not in covered and entry["item_id"] not in alternatives]
        nights = {night: row for night, row in nights.items() if night in retained_nights}
        lodging = {**lodging, "overnights": list(nights.values()),
                   "commitments": [row for row in lodging.get("commitments", [])
                                   if row["date"] in replan["scope"]["dates"] and row["item_id"] not in covered]}
    augmented = commitment_entries(entries, lodging.get("commitments", []), facts)
    planned = {}
    if replan:
        from bianliang.planning.replan import planned_vendors

        planned = planned_vendors(replan)
    parts = daily_parts(snapshot_id, augmented, document, groups, dates, nights, facts, provider,
                        replan, model_estimates, show_estimates, report_routes,
                        basket_dishes=basket_dish_ids(original_entries, facts.get("catalog", {})),
                        occupied_dishes=occupied_dish_ids(occupied), planned_vendors=planned,
                        booked_dates=booked_dates, prune_vendors=prune_vendors,
                        # 沿用的备选店不再去，系统补饭也不挑它（总纲第 6 节 VA1，同 planner/policy.py other_meals_at）。
                        skipped_vendors=frozenset(facts.get("catalog", {}).get(item, {}).get("vendor_id") for item in alternatives) - {None})
    snapshot = merge_parts(parts, snapshot_id, entries, document, lodging, expense_context)
    if replan:
        from bianliang.planning.replan import protect_and_rename

        from bianliang.planning.replan import alternative_outcome

        protect_and_rename(snapshot, replan)
        snapshot["entries"] = deepcopy(original_entries)
        for item, used in alternatives.items():
            snapshot["outcomes"][item] = alternative_outcome(original_entries, item, used)
    required_options = fixed_commitments(snapshot, snapshot_id)
    classify_transfer_gaps(snapshot, augmented, required_options)
    usable_items = {item for row in snapshot["activities"] for item in row["satisfies_items"]}
    for gap in snapshot["gaps"]:
        if gap.get("item_id") in usable_items and gap["field"] != "commitments":
            gap["requirement"] = "advisory"
    for item in usable_items:
        snapshot["outcomes"].pop(item, None)
    missing = [str(night) for night in missing_nights(all_dates, nights)]
    if missing and lodging_failures is not None:
        # 重排只给本次范围内的晚上查酒店；范围外仍缺住宿的晚上照报缺口，但不冒称查过。
        searched = {str(night) for night in missing_nights(dates, nights)}
        for night in missing:
            fallback = {"lodging_reason": "hotel_no_usable_location", "message": LODGING_MESSAGE} if night in searched else {}
            details = lodging_failures.get(night, fallback)
            snapshot["gaps"].append(trip_gap(snapshot_id, night, "overnights", "overnights_required", nights=[night], **details))
    elif missing and not provisional:
        snapshot["gaps"].append(trip_gap(snapshot_id, dates[0], "overnights", "overnights_required", nights=missing))
    from bianliang.planning.costs import prepare_costs

    snapshot["weather"] = [daily_weather(current, part, weather) for current, part in zip(dates, parts)]
    apply_weather(snapshot)
    prepare_costs(snapshot, facts)
    blocking = [row for row in snapshot["gaps"] if row["requirement"] == "blocking"]
    status = "need_user_info" if any(row["kind"] == "user_info" for row in blocking) else "need_facts" if blocking else None
    snapshot["business_result"] = status
    snapshot["needs"] = [row for row in snapshot["gaps"] if row["kind"] == "user_info"]
    if status is None:
        excluded = {item for item, outcome in snapshot["outcomes"].items() if outcome["reason"] == "excluded_by_diet"}
        eligible_groups = {row["interest_group"] for row in augmented if row["item_id"] not in excluded and row["priority"] != "backup"}
        filtered_groups = [group for group in groups if group in eligible_groups] if excluded else groups
        interests = [Interest(item_id=entry["item_id"], item_type=facts.get("catalog", {}).get(entry["item_id"], {}).get(
                              "item_type", entry["item_id"].split(":")[0]),
                              group=entry["interest_group"], priority=entry["priority"], rank=entry.get("rank"),
                              timing=planner_timing(entry, document)) for entry in augmented if entry["item_id"] not in excluded]
        snapshot["planner_input"] = PlannerInput(
            input_snapshot_id=snapshot_id, policy_version=POLICY.policy_version,
            budget={"max_seconds": POLICY.max_seconds, "workers": POLICY.workers},
            day=snapshot["days"][0], days=snapshot["days"], interests=interests,
            activities=snapshot["activities"], transfers=snapshot["transfers"],
            rests=snapshot["rests"], meal_needs=snapshot["meal_needs"], participating_groups=filtered_groups,
            occupied_dining=occupied,
            pace=value(document, "pace", "balanced"), play_eat_focus=value(document, "play_eat_focus", "balanced"),
            required_options=required_options, scoped_dates=bool(replan and replan["scope"].get("input_changes")),
        ).model_dump(mode="json")
    snapshot["available_facts"] = facts
    return snapshot


def planner_timing(entry, document):
    from pydantic import ValidationError
    from bianliang.planner.contract import InterestTiming
    from bianliang.planning.input_adjustments import preference
    from bianliang.planning.prepare import clock_minute

    try:
        timing = preference(entry, value(document, "dates", {}).get("start_date"))
        timing.pop("trip_day", None)
        if timing:
            return InterestTiming.model_validate({key: clock_minute(val) if key in ("start", "end") else val
                                                  for key, val in timing.items()})
    except (AttributeError, ValueError, TypeError, ValidationError):
        return None
    return None


def daily_weather(day, part, weather):
    from bianliang.providers.coordinates import gcj02_point

    location = part["trip_day"]["start"] if part["trip_day"] else None
    if location and is_open_endpoint(location["loc_id"]):
        locations = (part["locations"][row["loc_id"]] for row in part["activities"] if not row["parent_activity_id"])
        location = next((place for place in locations if gcj02_point(place["lon"], place["lat"], place["coordinate_system"])),
                        part["trip_day"]["end"])
    elif not location or location.get("lat") is None or location.get("lon") is None:
        park = next((row for row in part["activities"] if row["kind"] == "park_visit"
                     and part["locations"][row["loc_id"]].get("lat") is not None), None)
        location = part["locations"][park["loc_id"]] if park else location
    if weather is None:
        return {"date": str(day), "status": "unavailable", "reason": "provider_unavailable", "data": None}
    point = gcj02_point(location.get("lon"), location.get("lat"), location.get("coordinate_system")) if location else None
    result = weather.qweather_daily(*point, day) if point else weather.coordinate_gap(None, day)
    row = result.model_dump(mode="json")
    row["date"] = str(day)
    row["reason"] = result.reason or (result.error.code if result.error else None) or (result.status if result.status != "ok" else None)
    return row
