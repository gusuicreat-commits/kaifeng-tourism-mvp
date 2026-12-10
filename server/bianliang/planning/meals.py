from copy import deepcopy

from pydantic import MISSING

from bianliang.planner.contract import MealNeed
from bianliang.planner.meals import covers_meal_window
from bianliang.planner.policy import MEAL_SUGGESTIONS
from bianliang.requirements.defaults import daily_window

MEAL_LABELS = {"breakfast": "早饭", "lunch": "午饭", "dinner": "晚饭"}
MEAL_OMISSION_TEXT = {
    "diet_no_verified_dish": "因忌口没有确认合适的店，请自选",
    "meal_not_fit": "按当天出发时间和路程放不下，未安排{}",
    "meal_outside_window": "不在这天的出游时间里，未安排{}",
    "meal_outside_replan": "饭点不在这次调整的剩余时间里，未安排{}",
    "meal_overlap": "饭点重叠，这次行程没能单独安排{}",
    "meal_displaced_by_must": "为保证必去的地方，未安排{}",
    "meal_no_vendor": "附近没有这个时段营业的餐厅，未安排{}",
}


def earliest_meal(identities, needs):
    def order(identity):
        need = needs.get(identity)
        name = need.meal if need else identity.rsplit(":", 1)[-1]
        return (need.window_start if need else 1440, tuple(MEAL_LABELS).index(name) if name in MEAL_LABELS else 3, identity)

    return min(identities, key=order, default=None)


def assigned_meal(scheduled, candidates, day, needs):
    if scheduled.meal_need_id is not MISSING:
        return scheduled.meal_need_id
    return earliest_meal((identity for identity in candidates if (need := needs.get(identity))
                          and str(need.date) == str(day) and all(covers_meal_window(need, scheduled.start, scheduled.end))), needs)


def frozen_meal_content(content, snapshot):
    days = content.get("days") or [content["day"]]
    if not any(len(row.get("satisfies_meals", [])) > 1 for day in days for row in day.get("activities", [])):
        return content
    needs = {}
    while snapshot:
        for row in (snapshot.get("planner_input") or {}).get("meal_needs", []):
            needs.setdefault(row["need_id"], MealNeed.model_validate(row))
        snapshot = (snapshot.get("replan") or {}).get("base_preparation")
    slots = {}
    updated_days = deepcopy(days)
    for day in updated_days:
        for row in day["activities"]:
            if len(row.get("satisfies_meals", [])) > 1:
                slot = row["meal_need_id"] if "meal_need_id" in row else earliest_meal(row["satisfies_meals"], needs)
                slots[row["activity_id"]] = slot
                row.update(meal_need_id=slot, satisfies_meals=[slot] if slot else [])
    meals = []
    for meal in content.get("meals", []):
        kept = [identity for identity in meal["activity_ids"] if identity not in slots or slots[identity] == meal["need_id"]]
        if kept == meal["activity_ids"]:
            meals.append(meal)
        elif kept:
            meals.append({**meal, "activity_ids": kept})
        else:
            name = meal.get("meal") or meal["need_id"].rsplit(":", 1)[-1]
            meals.append({**meal, "activity_ids": [], "satisfied": False, "reason": "meal_overlap",
                          "reason_text": MEAL_OMISSION_TEXT["meal_overlap"].format(MEAL_LABELS[name])})
    return {**content, "day": updated_days[0], "days": updated_days, "meals": meals}


def clock_minute(clock):
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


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
        slot = result.setdefault(meal["meal"], {**meal, "date": str(day), "start": start, "end": end,
                                              "required": False, "substitutions": substitutions})
        slot["required"] |= row.get("required", False)
    return list(result.values())


def effective_meals(document, day, day_window=None):
    day_window = day_window or daily_window(document, day)
    result = []
    for meal in authorized_meals(document, day):
        start, end = meal["start"], meal["end"]
        start = max(start, clock_minute(day_window["start"]))
        end = min(end, clock_minute(day_window["end"]))
        if start + meal["stay_min"] <= end:
            result.append({**meal, "start": start, "end": end})
    return result
