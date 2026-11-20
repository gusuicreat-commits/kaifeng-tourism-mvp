from bianliang.planner.policy import MEAL_SUGGESTIONS

MEAL_LABELS = {"breakfast": "早饭", "lunch": "午饭", "dinner": "晚饭"}
MEAL_OMISSION_TEXT = {
    "meal_not_fit": "按当天出发时间和路程放不下，未安排{}",
    "meal_displaced_by_must": "为保证必去的地方，未安排{}",
    "meal_no_vendor": "附近没有这个时段营业的餐厅，未安排{}",
}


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


def authorized_meals(document, day):
    condition = document.get("meal_authorizations", {})
    state = condition.get("state", "unset")
    explicit = explicit_meals(condition)
    rows = explicit["meals"]
    if state == "unset":
        rows = [{"date": str(day), "meal": name} for name in MEAL_SUGGESTIONS]
    result = {}
    for row in rows:
        if str(row["date"]) != str(day):
            continue
        meal = meal_with_defaults(row)
        start, end = [clock_minute(meal["window"][key]) for key in ("start", "end")]
        substitutions = [sub["item_id"] for sub in explicit["snack_substitutions"]
                         if str(sub["date"]) == str(day) and sub["meal"] == meal["meal"]]
        result.setdefault(meal["meal"], {**meal, "date": str(day), "start": start, "end": end,
                                         "substitutions": substitutions})
    return list(result.values())


def effective_meals(document, day, day_window=None):
    day_window = day_window or daily_window(document, day)
    result = []
    for meal in authorized_meals(document, day):
        start, end = meal["start"], meal["end"]
        if day_window:
            start = max(start, clock_minute(day_window["start"]))
            end = min(end, clock_minute(day_window["end"]))
        if start + meal["stay_min"] <= end:
            result.append({**meal, "start": start, "end": end})
    return result
