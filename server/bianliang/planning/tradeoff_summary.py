from collections import Counter, defaultdict
from dataclasses import dataclass, field

from bianliang.planner.contract import is_in_park_meal_row
from bianliang.planner.park_time import breakdown, transition_minutes
from bianliang.planner.policy import POLICY
from bianliang.planning.meals import MEAL_LABELS
from bianliang.planning.timing_notices import clock_text
from bianliang.planning.transfers import is_open_endpoint


# PLANNING_RULES.md 5.1: offer the cheaper plan whenever it saves at least 20 yuan of known cost;
# the time difference is reported as observed, never used to hide the option.
_MIN_SAVING_MINOR = 2000
_SAME_MINUTES = 5
_WALKING_NOTE_M = 300


def scheduled_preferences(problem, schedule):
    activities = {row.activity_id: row for row in problem.activities}
    interests = {row.item_id: row for row in problem.interests if row.priority != 'backup'}
    hits, visits = {}, {}
    for row in schedule:
        activity = activities.get(row.activity_id)
        for item in activity.satisfies_items if activity else ():
            if item not in interests:
                continue
            visits[item] = row
            timing = interests[item].timing
            if timing and timing.date == row.date:
                hits[item, 'date'] = row
            if timing and timing.start is not None and timing.start <= row.start < (timing.end or timing.start + 1):
                hits[item, 'time'] = row
            if 'session_window_hit' in activity.policy_penalties:
                hits[item, 'session'] = row
    return hits, visits


def meal_dates(needs, slots):
    by_date = defaultdict(list)
    for need in sorted(needs, key=lambda need: (need.date, need.window_start, need.meal)):
        if need.need_id in slots:
            by_date[need.date].append(MEAL_LABELS[need.meal])
    return '、'.join(f"{day.month}月{day.day}日的{'和'.join(labels)}" for day, labels in by_date.items())


def compare_meal_plans(snapshot, problem, before_hits, alternative, before_slots, after_slots):
    after_hits, visits = scheduled_preferences(problem, alternative.schedule)
    entries = {entry['item_id']: entry for entry in snapshot['entries']}
    changed = defaultdict(list)
    for key in before_hits:
        if key not in after_hits:
            changed[key[0]].append(key[1])
    moves = []
    for item, keys in changed.items():
        original = before_hits[item, keys[0]]
        after = visits[item]
        entry = entries[item]
        timing = entry.get('expression', {}).get('timing') or {}
        original_date = f'{original.date.month}月{original.date.day}日' if 'date' in keys or original.date != after.date else ''
        new_date = f'{after.date.month}月{after.date.day}日' if original.date != after.date else ''
        period = timing.get('time_label') if 'time' in keys else None
        old_time = period or clock_text(original.start)
        moves.append(f"{entry.get('title') or item}从{original_date}{old_time}改到{new_date}{clock_text(after.start)}")
    restored = meal_dates(problem.meal_needs, after_slots - before_slots)
    omitted = meal_dates(problem.meal_needs, before_slots - after_slots)
    parts = [*moves, f'补回{restored}']
    if omitted:
        parts.append(f'{omitted}未安排')
    return '另有一个安排：' + '，'.join(parts) + '。', f'换回原安排后，{restored}未安排。'


def _park_wait(park, children):
    if not children or park.get("park_duration_fixed") or all(is_in_park_meal_row(child) for child in children):
        # In these cases the scheduled stay is deliberate tour time, not park waiting.
        return 0
    stay = breakdown(
        park["end"] - park["start"], park.get("park_base_min") or POLICY.entry_overhead_min,
        park.get("park_empty_min"), [child["end"] - child["start"] for child in children],
    )
    return max(0, stay.wait)


def _day_times(day, frozen):
    for edge in ("start", "end"):
        expected = frozen[edge]["loc_id"]
        actual = (day[edge] or {}).get("loc_id")
        if actual != (None if is_open_endpoint(expected) else expected):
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

    location = (day["start"] or {}).get("loc_id")
    previous, end = None, frozen["window_start"]
    moving = waiting = 0
    for position, row in enumerate(sorted(top, key=lambda row: row["start"])):
        gap = row["start"] - end
        if gap < 0:
            return None
        travel = 0
        if row["kind"] != "rest":
            identity, destination = row["activity_id"], row["loc_id"]
            if location is not None and destination != location:
                travel = legs.pop((previous, identity), None)
                if travel is None or travel > gap:
                    return None
            location, previous = destination, identity
        # Between stops the gap is travel plus waiting. Before the first stop only the travel
        # counts: a later departure is time at the start point, not waiting on the road.
        moving += travel
        if position:
            waiting += gap - travel
        end = row["end"]
        if row["kind"] == "park_visit":
            projects = children[row['activity_id']]
            moving += transition_minutes(len(projects))
            waiting += _park_wait(row, projects)

    back = 0
    if day["end"] and location is not None and location != day["end"]["loc_id"]:
        back = legs.pop((previous, None), None)
    if back is None or legs or end + back > frozen["window_end"]:
        return None
    # Include the return leg, not the remaining time until the end of the day window.
    return moving + back, waiting


def _plan_times(windows, days):
    if len(days) != len(windows) or {day["date"] for day in days} != windows.keys():
        return None
    moving = waiting = 0
    for day in days:
        times = _day_times(day, windows[day["date"]])
        if times is None:
            return None
        moving += times[0]
        waiting += times[1]
    return moving, waiting


def _plan_walking(days):
    """Known walking metres of the scheduled legs, or None when any walking leg lacks a distance."""
    total = 0
    for day in days:
        for leg in day["transfers"]:
            estimate = leg["estimate"] or {}
            if estimate.get("mode") != "walk":
                continue
            meters = estimate.get("walking_m")
            if not isinstance(meters, int) or meters < 0:
                return None
            total += meters
    return total


def _activities(days):
    return {row["activity_id"] for day in days for row in day["activities"]}


@dataclass
class PaceComponents:
    ride: int
    wait: int
    walking: int | None
    unsplit_legs: Counter = field(default_factory=Counter)


def pace_components(windows, days):
    times = _plan_times(windows, days)
    if times is None:
        return None
    result = PaceComponents(0, times[1], _plan_walking(days))
    for day in days:
        for leg in day['transfers']:
            estimate = leg['estimate']
            mode = estimate['mode']
            if mode in ('walk', 'bike'):
                continue
            if mode not in ('drive', 'taxi'):
                result.unsplit_legs[day['date'], estimate['from_loc'], estimate['to_loc'], mode, estimate['minutes']] += 1
                continue
            pickup = (estimate.get('source_ref') or {}).get('taxi_wait_min', 0) if mode == 'taxi' else 0
            if type(pickup) is not int or not 0 <= pickup <= estimate['minutes']:
                return None
            result.ride += estimate['minutes'] - pickup
            result.wait += pickup
    return result


def pace_note(before, after):
    if before is None or after is None:
        return None
    parts = []
    if before.unsplit_legs == after.unsplit_legs:
        ride, wait = after.ride - before.ride, after.wait - before.wait
        if ride >= _SAME_MINUTES:
            parts.append(f'多坐车约 {ride} 分钟')
        if wait >= _SAME_MINUTES:
            parts.append(f'多等约 {wait} 分钟')
    if before.walking is not None and after.walking is not None:
        walk = after.walking - before.walking
        if walk >= _WALKING_NOTE_M:
            parts.append(f'多走约 {round(walk, -2)} 米')
    return '按当前行程估算，排进去要' + '、'.join(parts) + '。' if parts else None


def _time_phrase(extra):
    if abs(extra) < _SAME_MINUTES:
        return "路上和等候时间差不多"
    return f"路上和等候合计{'多' if extra > 0 else '少'}约 {abs(extra)} 分钟"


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
    default_times = _plan_times(windows, default_days)
    money_times = _plan_times(windows, money_days)
    if default_times is None or money_times is None:
        return None
    extra_minutes = sum(money_times) - sum(default_times)

    if money_costs["unknown_count"]:
        if _unknown_expenses(snapshot, money_days, money_costs) - _unknown_expenses(snapshot, default_days, default_costs):
            return None
    note = "部分价格未知。" if default_costs["unknown_count"] or money_costs["unknown_count"] else ""
    yuan = (saving + 50) // 100
    default_walk, money_walk = _plan_walking(default_days), _plan_walking(money_days)
    extra_walk = money_walk - default_walk if default_walk is not None and money_walk is not None else 0
    walk_more = extra_walk >= _WALKING_NOTE_M
    walked = round(abs(extra_walk), -2)
    money_parts = [f"已知费用少约 {yuan} 元", _time_phrase(extra_minutes)]
    default_parts = [_time_phrase(-extra_minutes)]
    if walk_more:
        money_parts.append(f"多走约 {walked} 米")
        default_parts.append(f"少走约 {walked} 米")
    elif extra_minutes < _SAME_MINUTES and _activities(default_days) != _activities(money_days):
        # Without more time or walking, the saving comes from eating at different shops.
        money_parts.append("部分饭店换成了别家")
        default_parts.append("用的是原来的饭店")
    default_parts.append(f"已知费用多约 {yuan} 元")
    return f"另有一个安排：{'，'.join(money_parts)}。{note}", f"另有一个安排：{'，'.join(default_parts)}。{note}"
