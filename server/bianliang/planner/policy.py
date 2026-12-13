from collections import defaultdict
from dataclasses import dataclass

from .contract import Interest, is_open_endpoint

POLICY_VERSION = "s19-v2"
STAGED_POLICY_VERSIONS = (POLICY_VERSION, "s19-v1")
PREVIOUS_POLICY_VERSION = "s18-v2"
LEGACY_POLICY_VERSION = "s18-v1"
ENGINE_VERSION = "cpsat-wb1-1"
PACE_LIMIT = {"more": None, "balanced": 60, "relaxed": 20}


@dataclass(frozen=True)
class PlanningPolicy:
    policy_version: str = POLICY_VERSION
    max_seconds: float = 25.0
    workers: int = 1
    dense_route_pairs: int = 4096
    seed_time_share: float = 0.55
    # 大小行程同一计算量（25 秒 × 0.32 = 8）：再多只多证明最优、排法不变；稠密只决定搜索方式（总纲第 10 节）。
    work_per_second: float = 0.32
    solve_cleanup_seconds: float = 0.12
    max_adjustments_per_kind: int = 3
    max_trials: int = 6
    entry_overhead_min: int = 20
    park_base_min: int = 45
    empty_park_max_min: int = 240
    in_park_transition_min: int = 15
    meal_ranked_limit: int = 5
    meal_ranked_vendors_per_dish: int = 2
    meal_nearby_limit: int = 3
    meal_min_vendors: int = 6
    basket_dish_vendor_limit: int = 5
    meal_rank_step_min: int = 15
    in_park_meal_penalty_min: int = 30
    # Rank rewards dwarf minute-level travel preferences; none of these relax hard constraints.
    want_base: int = 10_000
    rank_step: int = 100
    rank_middle: int = 50
    rank_cap: int = 100
    focus_multiplier: int = 2
    relaxed_station_penalty: int = 200
    more_station_reward: int = 200
    station_penalty: int = 1
    system_station_penalty: int = 10
    travel_minute_penalty: int = 2
    idle_minute_penalty: int = 1
    empty_interest_day_weight: int = 1
    session_start_tiebreak: int = 1
    walking_meter_penalty: int = 1
    session_window_miss_penalty: int = 500


POLICY = PlanningPolicy()
MEAL_SUGGESTIONS = {
    "breakfast": {"window": {"start": "07:00", "end": "08:30"}, "stay_min": 30},
    "lunch": {"window": {"start": "11:00", "end": "13:30"}, "stay_min": 60},
    "dinner": {"window": {"start": "17:00", "end": "19:00"}, "stay_min": 60},
}


def interest_score(interest: Interest, focus: str) -> int:
    rank = interest.rank if interest.rank is not None else POLICY.rank_middle
    score = POLICY.want_base + (POLICY.rank_cap - min(rank, POLICY.rank_cap)) * POLICY.rank_step
    return score * (POLICY.focus_multiplier if interest.group == focus else 1)


def ranked_key(interest: Interest, focus: str):
    return (interest.rank is None, interest.rank or 0, focus != "balanced" and interest.group != focus, interest.item_id)


def selection_bounds(interest):
    return int(interest.priority == 'must'), int(interest.priority != 'backup')


def coverage_groups(problem):
    if problem.coverage_required():
        eligible = [row for row in problem.interests if selection_bounds(row)[1]]
        exempt = {row.group for row in problem.coverage_exceptions}
        for group in sorted(set(problem.participating_groups) - exempt):
            yield group, {row.item_id for row in eligible if row.group == group}
        if exempt:
            yield 'any', {row.item_id for row in eligible}


def field(row, name):
    return row[name] if isinstance(row, dict) else getattr(row, name)


def committed(activities, required_options, item, paid_items=()):
    """这家店已预约（某个预约的可选活动全是这家店的）或有付款记录：一定要去，不作备选（总纲第 6 节 VA1）。"""
    identities = {field(row, "activity_id") for row in activities if item in field(row, "satisfies_items")}
    return item in paid_items or any(set(options) <= identities for options in required_options)


def shortest_minutes(endpoint, edges):
    """Shortest transfer-only paths relax stop, order, and stay constraints."""
    if is_open_endpoint(endpoint):
        return {}
    distances = {endpoint: 0}
    # 每日转场近似稠密图，直接选出未确定距离最小的地点。
    pending = {endpoint}
    while pending:
        loc = min(pending, key=distances.__getitem__)
        pending.remove(loc)
        minutes = distances[loc]
        for target, travel in edges.get(loc, ()):
            arrival = minutes + travel
            if target not in distances or arrival < distances[target]:
                distances[target] = arrival
                pending.add(target)
    return distances


def endpoint_travel_bounds(problem, mode_choices):
    by_day = defaultdict(dict)
    for leg in problem.transfers:
        by_day[leg.date or problem.day.date][leg.from_loc, leg.to_loc] = leg.minutes
    for day in problem.trip_days:
        minutes = by_day[day.date]
        minutes.update({pair: min(option["minutes"] for option in options)
                        for pair, options in (mode_choices or {}).get(day.date, {}).items()})
        forward, reverse = defaultdict(list), defaultdict(list)
        for (origin, target), travel in minutes.items():
            if not is_open_endpoint(origin) and not is_open_endpoint(target):
                forward[origin].append((target, travel))
                reverse[target].append((origin, travel))
        yield day.date, (shortest_minutes(day.start.loc_id, forward), shortest_minutes(day.end.loc_id, reverse))


def fits_window(row, day, inbound, outbound):
    """Use transfer lower bounds only. Missing routes and open endpoints add zero."""
    start = max(row.earliest_start, day.window_start + inbound)
    if row.fixed_start is not None:
        if start > row.fixed_start:
            return False
        start = row.fixed_start
    return (start + row.duration_min <= min(row.latest_end, day.window_end - outbound)
            and (row.last_entry is None or start <= row.last_entry))


def dish_sellers(problem, *, mode_choices=None):
    """篮子里的菜 → 有放得下的合并站的门店（总纲第 6 节）。"""
    combined = [row for row in problem.activities if row.item_id and len(row.satisfies_items) > 1]
    if not combined:
        return {}
    days = {day.date: day for day in problem.trip_days}
    bounds = dict(endpoint_travel_bounds(problem, mode_choices))
    sellers = {}
    for row in combined:
        day = days[row.date or problem.day.date]
        inbound, outbound = bounds[day.date] if row.parent_activity_id is None else ({}, {})
        if fits_window(row, day, inbound.get(row.loc_id, 0), outbound.get(row.loc_id, 0)):
            for item in row.satisfies_items:
                if item != row.item_id:
                    sellers.setdefault(item, set()).add(row.item_id)
    return sellers


def other_meals_at(activities, item):
    """在这家店吃、却不算去过这家店的一站（系统补饭、单吃某道菜）。总纲第 6 节 VA1：作备选的店这些也不排，
    免得兴趣去向写“不再安排”却去了，按店记的付款也抵不上。"""
    def vendor(row):
        dining = field(row, "dining")
        return None if dining is None else field(dining, "vendor_id")

    vendors = {vendor(row) for row in activities if field(row, "item_id") == item} - {None}
    return [row for row in activities if field(row, "item_id") != item and vendor(row) in vendors]


def eaten_elsewhere(activities, sellers, dish, exclude):
    """篮子里卖这道菜的别家店（除去 exclude）“在那家吃这道菜”的一站（总纲第 6 节 VA1：排进了其中一站，exclude 就是备选）。"""
    return [row for row in activities if field(row, "item_id") in sellers - {exclude} and dish in field(row, "satisfies_items")]


def pace_exclusion(limit, delta):
    if limit is not None and delta > 100 * limit:
        return {'reason': 'pace_cost_exceeded', 'delta_minutes': (delta + 499) // 500 * 5}


def rank_displacement(item_id):
    return {'reason': 'displaced_by_higher_rank', 'related_items': [item_id]}
