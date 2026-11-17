from typing import Literal, get_args

MealName = Literal["breakfast", "lunch", "dinner"]
MealPeriod = Literal[MealName, "late_night"]
MEAL_NAMES = frozenset(get_args(MealName))
MEAL_PERIODS = frozenset(get_args(MealPeriod))


def serves_meal(periods: list[str], meal: MealName) -> bool:
    return meal in MEAL_NAMES and meal in periods
