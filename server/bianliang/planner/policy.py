from dataclasses import dataclass

from .contract import Interest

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


def day_windows(problem):
    """日期 → (开始, 结束) 分钟；problem 可以是 PlannerInput 或它的字典。单日行程里活动不带日期时用 None。"""
    days = field(problem, "days") or [field(problem, "day")]
    windows = {field(day, "date"): (field(day, "window_start"), field(day, "window_end")) for day in days}
    first = days[0]
    windows[None] = (field(first, "window_start"), field(first, "window_end"))
    return {str(key) if key is not None else None: value for key, value in windows.items()} | windows


def committed(activities, required_options, item):
    """这家店已预约（某个预约的可选活动全是这家店的）或已付过钱：一定要去，不作备选（总纲第 6 节 VA1）。"""
    def reason(row):
        cost = field(row, "cost") or {}
        return cost.get("reason") if isinstance(cost, dict) else cost.reason

    mine = [row for row in activities if item in field(row, "satisfies_items")]
    identities = {field(row, "activity_id") for row in mine}
    return (any(set(options) <= identities for options in required_options)
            or any(reason(row) == "covered_by_expense" for row in mine))


def dish_sellers(activities):
    """篮子里的菜 → 篮子里卖它、并生成了“在这家店吃这道菜”一站的店（总纲第 6 节）。activities 可以是对象或字典。"""
    sellers = {}
    for row in activities:
        item_id, items = field(row, "item_id"), field(row, "satisfies_items")
        if item_id and len(items) > 1:
            for item in items:
                if item != item_id:
                    sellers.setdefault(item, set()).add(item_id)
    return sellers


def fits_day(row, windows):
    """这一站在当天出游时段和营业段里放得下（含最晚入店、固定时段）。windows：日期 → (开始, 结束) 分钟。"""
    day_start, day_end = windows.get(field(row, "date"), (0, 1440))
    start = max(field(row, "earliest_start"), day_start, field(row, "fixed_start") or 0)
    last = field(row, "last_entry")
    return start + field(row, "duration_min") <= min(field(row, "latest_end"), day_end) and (last is None or start <= last)


def serving_visits(activities, sellers, dish, exclude, windows):
    """篮子里卖这道菜的别家店（除去 exclude），在它能吃到这道菜的那天去的活动（总纲第 6 节 VA1：去了这样一家，exclude 就是备选）。"""
    pairable = {(field(row, "item_id"), field(row, "date")) for row in activities
                if field(row, "item_id") in sellers and dish in field(row, "satisfies_items") and fits_day(row, windows)}
    return [row for row in activities if field(row, "item_id") in sellers - {exclude}
            and (field(row, "item_id"), field(row, "date")) in pairable]


def pace_exclusion(limit, delta):
    if limit is not None and delta > 100 * limit:
        return {'reason': 'pace_cost_exceeded', 'delta_minutes': (delta + 499) // 500 * 5}


def rank_displacement(item_id):
    return {'reason': 'displaced_by_higher_rank', 'related_items': [item_id]}
