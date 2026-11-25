from collections import defaultdict
from typing import Literal, get_args

MealName = Literal["breakfast", "lunch", "dinner"]
MealPeriod = Literal[MealName, "late_night"]
MEAL_NAMES = frozenset(get_args(MealName))
MEAL_PERIODS = frozenset(get_args(MealPeriod))
HEAVY_REPEAT_KEYS = {"same_day_vendor", "pair"}


def serves_meal(periods: list[str], meal: MealName) -> bool:
    return meal in MEAL_NAMES and meal in periods


def matches_meal_need(need, activity_date, satisfies_meals) -> bool:
    return activity_date == need.date and need.need_id in satisfies_meals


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


def dining_repeat_keys(dining, *, system_day=None):
    keys = []
    if system_day is not None:
        keys.append(("same_day_vendor", system_day, dining.vendor_id))
    if dining.dish_id is not None:
        keys.extend([("pair", dining.vendor_id, dining.dish_id), ("dish", dining.dish_id)])
    keys.append(("vendor", dining.vendor_id))
    return keys


def _repeat_signal(cp, signals, name):
    if any(signal is True for signal in signals):
        return True
    if len(signals) < 2:
        return next(iter(signals), None)
    conflict = cp.new_bool_var(name)
    cp.add_max_equality(conflict, signals)
    return conflict


def meal_repeat_terms(model, conjunction):
    cp = model.cp
    occupied = {key for dining in model.problem.occupied_dining for key in dining_repeat_keys(dining)}
    groups = defaultdict(list)
    system_meals = []
    for row in model.problem.activities:
        if row.dining is None or (row.meal_pick is None and row.origin != "basket"):
            continue
        present = model.intervals[row.activity_id].present
        system_day = model.object_dates[row.activity_id] if row.meal_pick is not None else None
        keys = dining_repeat_keys(row.dining, system_day=system_day)
        for key in keys:
            groups[key].append(present)
        if row.meal_pick is not None:
            system_meals.append((row.activity_id, present, keys))

    repeats = {}
    for key in dict.fromkeys(key for _, _, keys in system_meals for key in keys):
        if key in occupied:
            repeats[key] = True
        elif len(groups[key]) > 1:
            count = sum(groups[key])
            repeats[key] = signal = cp.new_bool_var(f"dining_repeat:{key}")
            cp.add(count >= 2).only_enforce_if(signal)
            cp.add(count <= 1).only_enforce_if(~signal)

    heavy, light = [], []
    for identity, present, keys in system_meals:
        severe = _repeat_signal(cp, [repeats[key] for key in keys if key in repeats and key[0] in HEAVY_REPEAT_KEYS],
                                f"heavy_conflict:{identity}")
        if severe is True:
            heavy.append(present)
            continue
        if severe is not None:
            heavy.append(conjunction(cp, [present, severe], f"heavy_repeat:{identity}"))
        mild = _repeat_signal(cp, [repeats[key] for key in keys if key in repeats and key[0] not in HEAVY_REPEAT_KEYS],
                              f"light_conflict:{identity}")
        if mild is not None:
            checks = [present] if mild is True else [present, mild]
            if severe is not None:
                checks.append(~severe)
            light.append(conjunction(cp, checks, f"light_repeat:{identity}") if len(checks) > 1 else present)
    return heavy, light
