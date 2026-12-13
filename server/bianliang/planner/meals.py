from collections import defaultdict
from typing import Literal, get_args

MealName = Literal["breakfast", "lunch", "dinner"]
MealPeriod = Literal[MealName, "late_night"]
MEAL_NAMES = frozenset(get_args(MealName))
MEAL_PERIODS = frozenset(get_args(MealPeriod))


def serves_meal(periods: list[str], meal: MealName) -> bool:
    return meal in MEAL_NAMES and meal in periods


def matches_meal_need(need, activity_date, satisfies_meals) -> bool:
    return activity_date == need.date and need.need_id in satisfies_meals


def overlapping_meals(needs):
    for index, first in enumerate(needs):
        for second in needs[index + 1:]:
            minutes = min(first.window_end, second.window_end) - max(first.window_start, second.window_start)
            if first.date == second.date and minutes > 0:
                yield first, second, minutes


def covers_meal_window(need, start, end, *, duration=None, inverse=False):
    """Return the start, end and duration checks as booleans or CP expressions."""
    duration = end - start if duration is None else duration
    if inverse:
        return start < need.window_start, end > need.window_end, duration < need.stay_min
    return start >= need.window_start, end <= need.window_end, duration >= need.stay_min


def meal_satisfied(basket_count: int, system_count: int, current_policy: bool) -> bool:
    if not current_policy:
        return basket_count + system_count == 1
    return (basket_count > 0 and system_count == 0) or (basket_count == 0 and system_count == 1)


def occupied_dish_ids(rows):
    """旧行程只记录 dish_id，新合并站的 dish_ids 包含首道菜。"""
    return {dish for row in rows for dish in (row.get("dish_ids") or [row.get("dish_id")]) if dish}


def dining_repeat_keys(dining):
    keys = []
    for dish_id in dict.fromkeys(dining.dishes()):
        keys.extend([("pair", dining.vendor_id, dish_id), ("dish", dish_id)])
    keys.append(("vendor", dining.vendor_id))
    return keys


def _repeat_signal(cp, signals, name):
    if cp is None:
        return any(signals)
    if any(signal is True for signal in signals):
        return True
    if len(signals) < 2:
        return next(iter(signals), None)
    conflict = cp.new_bool_var(name)
    cp.add_max_equality(conflict, signals)
    return conflict


def _ranked_conflicts(model, kinds, assignment=None):
    cp = model.cp if assignment is None else None
    occupied = {key for dining in model.problem.occupied_dining for key in dining_repeat_keys(dining)}
    groups = defaultdict(list)
    system_meals = []
    for row in model.problem.activities:
        if row.dining is None or (row.meal_pick is None and row.origin != "basket"):
            continue
        present = model.intervals[row.activity_id].present
        if assignment is not None:
            if not assignment.boolean_value(present):
                continue
            present = True
        keys = [key for key in dining_repeat_keys(row.dining) if key[0] in kinds]
        for key in keys:
            groups[key].append(present)
        if row.meal_pick is not None:
            system_meals.append((row.activity_id, present, keys))

    repeats = {}
    for key in dict.fromkeys(key for _, _, keys in system_meals for key in keys):
        if key in occupied:
            repeats[key] = True
        elif len(groups[key]) > 1:
            if cp is None:
                repeats[key] = True
                continue
            count = sum(groups[key])
            repeats[key] = signal = cp.new_bool_var(f"dining_repeat:{key}")
            cp.add(count >= 2).only_enforce_if(signal)
            cp.add(count <= 1).only_enforce_if(~signal)

    for identity, present, keys in system_meals:
        conflict = _repeat_signal(cp, [repeats[key] for key in keys if key in repeats], f"dining_conflict:{identity}")
        if conflict is not None:
            yield identity, present, conflict


def daily_vendor_groups(model):
    groups = defaultdict(dict)
    for row in model.problem.activities:
        covers = model.meal_covers.get(row.activity_id)
        if row.dining and covers:
            groups[model.object_dates[row.activity_id], row.dining.vendor_id][row.activity_id] = covers
    return [rows for rows in groups.values() if len(rows) > 1 and len(set().union(*rows.values())) > 1]


def heavy_meal_terms(model, groups, conjunction, assignment=None):
    cp = model.cp if assignment is None else None
    terms = defaultdict(list)
    for rows in groups:
        if assignment is not None:
            rows = {identity: {slot: True for slot, cover in covers.items() if assignment.boolean_value(cover)}
                    for identity, covers in rows.items()}
        peer_signals = {}
        for identity, covers in rows.items():
            for slot, cover in covers.items():
                key = (slot, identity if len(covers) > 1 else None)
                if key not in peer_signals:
                    peers = [other_cover for other, slots in rows.items() if other != identity
                             for other_slot, other_cover in slots.items() if other_slot != slot]
                    peer_signals[key] = _repeat_signal(cp, peers, f"other_meal:{slot}:{identity}")
                if (other_meal := peer_signals[key]) is not None:
                    terms[identity].append(conjunction(cp, [cover, other_meal], f"same_day_vendor:{slot}:{identity}"))
    for identity, present, conflict in _ranked_conflicts(model, {"pair"}, assignment):
        terms[identity].append(present if conflict is True else conjunction(cp, [present, conflict], f"pair:{identity}"))
    return {identity: _repeat_signal(cp, signals, f"heavy_repeat:{identity}") for identity, signals in terms.items()}


def light_meal_terms(model, heavy, conjunction, assignment=None):
    terms = []
    for identity, present, conflict in _ranked_conflicts(model, {"dish", "vendor"}, assignment):
        checks = [present] if conflict is True else [present, conflict]
        if identity in heavy:
            checks.append(~heavy[identity] if assignment is None else not heavy[identity])
        terms.append(conjunction(model.cp, checks, f"light_repeat:{identity}") if len(checks) > 1 else present)
    return terms
