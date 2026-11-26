from collections import Counter, defaultdict

from bianliang.planner.contract import is_in_park_meal_row
from bianliang.planner.park_time import breakdown, transition_minutes
from bianliang.planner.policy import POLICY


_MIN_SAVING_MINOR = 2000
_MIN_EXTRA_MINUTES = 10


def _park_minutes(park, children):
    if not children:
        return 0
    if park.get("park_duration_fixed") or all(is_in_park_meal_row(child) for child in children):
        # In these cases the scheduled stay is deliberate tour time, not park waiting.
        return transition_minutes(len(children))
    stay = breakdown(
        park["end"] - park["start"], park.get("park_base_min") or POLICY.entry_overhead_min,
        park.get("park_empty_min"), [child["end"] - child["start"] for child in children],
    )
    return stay.transition + max(0, stay.wait)


def _day_minutes(day, frozen):
    if any(day[edge]["loc_id"] != frozen[edge]["loc_id"] for edge in ("start", "end")):
        return None
    legs = {}
    for leg in day["transfers"]:
        estimate = leg["estimate"]
        minutes = estimate.get("minutes") if estimate is not None else None
        if not isinstance(minutes, int) or minutes < 0:
            return None
        legs[leg["from_activity_id"], leg["to_activity_id"]] = minutes

    children, top = defaultdict(list), []
    for row in day["activities"]:
        if row["kind"] == "unknown":
            return None
        parent = row.get("parent_activity_id")
        (children[parent] if parent is not None else top).append(row)

    location = day["start"]["loc_id"]
    previous, end = None, frozen["window_start"]
    total = 0
    for row in sorted(top, key=lambda row: row["start"]):
        gap = row["start"] - end
        if gap < 0:
            return None
        if row["kind"] != "rest":
            identity, destination = row["activity_id"], row["loc_id"]
            if destination != location:
                travel = legs.pop((previous, identity), None)
                if travel is None or travel > gap:
                    return None
            location, previous = destination, identity
        # The gap already includes inbound travel and any wait, including before the first stop.
        total += gap
        end = row["end"]
        if row["kind"] == "park_visit":
            total += _park_minutes(row, children[row["activity_id"]])

    back = 0 if location == day["end"]["loc_id"] else legs.pop((previous, None), None)
    if back is None or legs or end + back > frozen["window_end"]:
        return None
    # Include the return leg, not the remaining time until the end of the day window.
    return total + back


def _plan_minutes(windows, days):
    if len(days) != len(windows) or {day["date"] for day in days} != windows.keys():
        return None
    count = 0
    for day in days:
        minutes = _day_minutes(day, windows[day["date"]])
        if minutes is None:
            return None
        count += minutes
    return count


def _activity_expense_subject(item, activity, detail):
    if item["category"] == "food":
        dining = activity.get("dining") or {}
        if vendor := dining.get("vendor_id") or detail.get("vendor_id"):
            dish = dining.get("dish_id") or detail.get("food_id")
            return ("vendor", vendor, dish)
    if item["category"] == "tickets":
        if activity["kind"] == "session":
            # A direct ticket could depend on the specific performance; a named product is stable.
            if item.get("ticket_product_id"):
                if program := detail.get("program_id"):
                    return ("program", program)
            elif session := detail.get("session_id"):
                return ("session", session)
        elif place := detail.get("place_id"):
            return ("place", place)
    return None


def _unknown_expenses(snapshot, days, costs):
    # Transfer cost indices can shift between plans, so compare the dated route and mode.
    routes = {
        f"{day['date']}:{index}": (estimate["from_loc"], estimate["to_loc"], estimate["mode"])
        for day in days for index, leg in enumerate(day["transfers"])
        if (estimate := leg["estimate"])
    }
    activities = {row["activity_id"]: row for day in days for row in day["activities"]}
    details = snapshot.get("activity_details", {})
    unknown = Counter()
    for item in costs["items"]:
        if item["known"]:
            continue
        identity, transfer = item.get("activity_id"), item.get("transfer")
        subject = (_activity_expense_subject(item, activities[identity], details.get(identity, {}))
                   if identity in activities else None)
        if subject is None:
            subject = ("dated", item["date"], identity, item.get("night"), routes.get(transfer, transfer))
        unknown[item["category"], subject, item.get("ticket_product_id"), item.get("reason"),
                item.get("unit"), item.get("quantity")] += 1
    return unknown


def compare_plans(snapshot, default_days, default_costs, money_days, money_costs) -> tuple[str, str] | None:
    """Compare reviewed candidate_days in the same frozen planning scope."""
    saving = default_costs["known_total_minor"] - money_costs["known_total_minor"]
    if saving < _MIN_SAVING_MINOR:
        return None

    planner = snapshot["planner_input"]
    windows = {day["date"]: day for day in planner.get("days") or [planner["day"]]}
    default_minutes = _plan_minutes(windows, default_days)
    money_minutes = _plan_minutes(windows, money_days)
    if default_minutes is None or money_minutes is None:
        return None
    extra_minutes = money_minutes - default_minutes
    if extra_minutes < _MIN_EXTRA_MINUTES:
        return None

    if money_costs["unknown_count"]:
        if _unknown_expenses(snapshot, money_days, money_costs) - _unknown_expenses(snapshot, default_days, default_costs):
            return None
    note = "部分价格未知。" if default_costs["unknown_count"] or money_costs["unknown_count"] else ""
    yuan = (saving + 50) // 100
    return (
        f"另有一个安排：已知费用少约 {yuan} 元，路上和等候合计多约 {extra_minutes} 分钟。{note}",
        f"另有一个安排：路上和等候合计少约 {extra_minutes} 分钟，已知费用多约 {yuan} 元。{note}",
    )
