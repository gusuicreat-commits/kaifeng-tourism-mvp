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


def dining_keys(dining):
    return [key for key in (("vendor", dining.vendor_id), ("dish", dining.dish_id)) if key[1] is not None]


def repeated_meals(model, conjunction):
    cp = model.cp
    used = {key for dining in model.problem.occupied_dining for key in dining_keys(dining)}
    basket = defaultdict(set)
    for row in model.problem.activities:
        if row.origin == "basket" and row.dining:
            for key in dining_keys(row.dining):
                basket[key].add(model.intervals[row.activity_id].present)
    prior = defaultdict(set)
    meals = sorted(model.problem.meal_needs, key=lambda meal: (meal.date, meal.window_start, meal.need_id))
    for meal in meals:
        current = defaultdict(set)
        for row in model.problem.activities:
            if row.meal_pick is None or row.dining is None or meal.need_id not in row.satisfies_meals:
                continue
            present = model.intervals[row.activity_id].present
            keys = dining_keys(row.dining)
            blockers = set().union(*(basket[key] | prior[key] for key in keys))
            if used.intersection(keys):
                yield present
            elif blockers:
                conflict = cp.new_bool_var(f"dining_conflict:{row.activity_id}")
                cp.add_max_equality(conflict, sorted(blockers, key=lambda literal: literal.index))
                yield conjunction(cp, [present, conflict], f"repeat_meal:{row.activity_id}")
            for key in keys:
                current[key].add(present)
        for key, selected in current.items():
            prior[key].update(selected)
