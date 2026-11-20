from bianliang.planner.policy import MEAL_SUGGESTIONS


def clock_minute(clock):
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def daily_window(document, day):
    field = document.get("day_windows", {})
    if field.get("state") == "value":
        windows = field["value"]
        return windows.get("overrides", {}).get(str(day), windows["default"])
    return None


def explicit_meals(condition):
    value = condition["value"] if condition.get("state") == "value" else {}
    return {key: value.get(key, []) for key in ("meals", "snack_substitutions")}


def meal_with_defaults(meal):
    default = MEAL_SUGGESTIONS[meal["meal"]]
    return {**meal, "window": meal.get("window") or default["window"], "stay_min": meal.get("stay_min") or default["stay_min"]}


def effective_meals(document, day, day_window=None):
    condition = document.get("meal_authorizations", {})
    state = condition.get("state", "unset")
    explicit = explicit_meals(condition)
    rows = explicit["meals"]
    if state == "unset":
        rows = [{"date": str(day), "meal": name} for name in MEAL_SUGGESTIONS]
    day_window = day_window or daily_window(document, day)
    result = {}
    for row in rows:
        if str(row["date"]) != str(day):
            continue
        meal = meal_with_defaults(row)
        start, end = [clock_minute(meal["window"][key]) for key in ("start", "end")]
        if day_window:
            start = max(start, clock_minute(day_window["start"]))
            end = min(end, clock_minute(day_window["end"]))
        if start + meal["stay_min"] > end:
            continue
        substitutions = [sub["item_id"] for sub in explicit["snack_substitutions"]
                         if str(sub["date"]) == str(day) and sub["meal"] == meal["meal"]]
        result.setdefault(meal["meal"], {**meal, "date": str(day), "start": start, "end": end,
                                         "substitutions": substitutions})
    return list(result.values())
