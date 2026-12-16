from datetime import date

from bianliang.content.diet import DishDiet
from bianliang.planning.facts import Facts
from bianliang.planner.contract import DiningIdentity, MealNeed, OccupiedDining, ScheduledActivity, is_in_park_meal_row
from bianliang.planner.meals import dining_repeat_keys
from bianliang.planner.park_time import breakdown
from bianliang.planner.traffic import peak_extra
from bianliang.planning.lodging import planned_stay
from bianliang.planning.meals import MEAL_LABELS, assigned_meal
from bianliang.planning.park_durations import park_estimate
from bianliang.planning.transfers import is_open_endpoint
from bianliang.content.show_schedule import SHOW_NOTE
from bianliang.planning.visit_durations import estimate

def duration_suggestions(snapshot, schedule=None):
    rows = (snapshot["activities"] if schedule is None else
            [row for day in candidate_days(snapshot, schedule) for row in day["activities"]])
    estimates = {}
    for row in rows:
        if not row["item_id"]:
            continue
        detail = snapshot["activity_details"][row["activity_id"]] if schedule is None else row
        estimate = detail.get("visit_duration")
        if estimate and estimate["basis"] not in ("user", "session"):
            estimates.setdefault(row["item_id"], {"item_id": row["item_id"], "title": detail["title"],
                                                  "kind": row["kind"], "date": row.get("date"),
                                                  "suggest_park_projects": detail.get("suggest_park_projects", False), **estimate})
    return list(estimates.values())


def park_duration(row, children, *, meals_only=False):
    minutes = row["end"] - row["start"]
    empty = row.get("park_empty_min")
    base = 0 if meals_only else row["park_base_min"]
    if meals_only and empty is None:
        empty = row["visit_duration"]["minutes"]
    project_minutes = [child["end"] - child["start"] for child in children]
    stay = breakdown(minutes, base, empty, project_minutes)
    if not meals_only and stay.free_tour == stay.base and not any(is_in_park_meal_row(child) for child in children):
        return park_estimate(stay.base, children, minutes, empty)
    labels = {"meal": "用餐", "session": "节目", "visit": "景点"}
    parts = []
    if stay.free_tour > stay.base:
        parts.append(f"自由游览 {stay.free_tour} 分钟（含入园）")
    elif not meals_only:
        parts.append(f"入园 {stay.base} 分钟")
    parts.extend(f"{labels[child['kind']]} {duration} 分钟" for child, duration in zip(children, project_minutes))
    if stay.transition:
        parts.append(f"移动 {stay.transition} 分钟（估计值，无路网依据）")
    if stay.wait > 0:
        parts.append(f"等候 {stay.wait} 分钟")
    return estimate(minutes, "park_projects", f"园区停留共 {minutes} 分钟：{' + '.join(parts)}。")


def _remember_dining(seen, keys, day, meal=None):
    for key in keys:
        if key not in seen or seen[key][0] is None:
            seen[key] = day, meal


def _meal_note(row, seen, keys, shared_meals):
    if shared_meals:
        meals = '和'.join(label for meal, label in MEAL_LABELS.items() if meal in shared_meals)
        vendor = (row.get('selected_vendor') or {}).get('title') or '同一家店'
        return f'{meals}都在{vendor}'
    ranked = row.get('meal_pick')
    dish = ranked['dish'] if ranked else row['title']
    for key in keys:
        if key not in seen:
            continue
        previous_day, meal = seen[key]
        day = date.fromisoformat(previous_day) if previous_day else None
        when = (f'{day.month}月{day.day}日' if day else '行程里') + MEAL_LABELS.get(meal, '')
        if key[0] == "pair":
            return f"{when}已在这家店安排过{dish}"
        if key[0] == "dish":
            if ranked:
                return f"{dish}行程里已有，换一家店尝尝"
            continue
        return f"{when}也安排了这家店"
    return row.get('meal_note')


def _scheduled_date(snapshot, activity, scheduled):
    return (activity or {}).get("date") or str(scheduled.date or snapshot["date"])


OFF_MEAL_NOTE = "不算正餐，算加餐"


def _daily_meal_notes(rows, needs, seen, previous_days, day):
    dining = [row for row in rows if row.get("dining")]
    for index, row in enumerate(dining):
        ranked = row.get("meal_pick")
        keys = dining_repeat_keys(DiningIdentity.model_validate(row['dining']))
        slots = row["satisfies_meals"]
        peers = dining[:index] if ranked else (other for other in dining if other is not row)
        shared = {needs[slot].meal for other in peers if other['dining']['vendor_id'] == row['dining']['vendor_id']
                  for slot in other['satisfies_meals'] if slots and slot not in slots}
        if shared:
            shared.update(needs[slot].meal for slot in slots)
        row['meal_note'] = _meal_note(row, seen if ranked else previous_days, keys, shared)
        if not slots and row.get("origin") == "basket" and any(str(need.date) == str(day) for need in needs.values()):
            # 不在饭点（或这顿已由别的站吃过）的那一站不算正餐，和餐次统计对得上。
            row['meal_note'] = "；".join(filter(None, [OFF_MEAL_NOTE, row['meal_note']]))
        if ranked:
            _remember_dining(seen, keys, day, needs[slots[0]].meal if slots else None)
    for row in dining:
        slots = row['satisfies_meals']
        keys = dining_repeat_keys(DiningIdentity.model_validate(row['dining']))
        _remember_dining(previous_days, keys, day, needs[slots[0]].meal if slots else None)


def _leg_estimate(transfer, departure):
    if transfer is None:
        return None
    result = transfer.copy()
    extra = peak_extra(transfer.get("peak_extra_min", 0), departure)
    if extra:
        result["minutes"] += extra
        result["peak_added_min"] = extra
    return result


def candidate_days(snapshot, schedule):
    diet = DishDiet(snapshot.get("document", {}))
    facts = Facts(snapshot.get("facts", {}))
    activities = {row["activity_id"]: row for row in snapshot["activities"]}
    rests = {row["rest_id"]: row for row in snapshot["planner_input"]["rests"]}
    days = snapshot["planner_input"].get("days") or [snapshot["planner_input"]["day"]]
    needs = {row["need_id"]: MealNeed.model_validate(row) for row in snapshot["planner_input"].get("meal_needs", [])}
    scheduled_rows = [ScheduledActivity.model_validate(row) for row in schedule]
    seen = {}
    for dining in snapshot["planner_input"].get("occupied_dining", []):
        keys = dining_repeat_keys(OccupiedDining.model_validate(dining))
        _remember_dining(seen, keys, dining.get("date"))
    previous_days = seen.copy()
    for scheduled in scheduled_rows:
        activity = activities.get(scheduled.activity_id)
        if activity and activity["origin"] == "basket" and activity.get("dining"):
            keys = dining_repeat_keys(DiningIdentity.model_validate(activity["dining"]))
            day = _scheduled_date(snapshot, activity, scheduled)
            slot = assigned_meal(scheduled, activity['satisfies_meals'], day, needs)
            _remember_dining(seen, keys, day, needs[slot].meal if slot in needs else None)
    stays = {row["night_date"]: planned_stay(row) for row in snapshot.get("overnights", [])}
    result = []
    for day in days:
        rows = []
        for scheduled in sorted(scheduled_rows, key=lambda row: (row.start, -row.end, row.activity_id)):
            activity = activities.get(scheduled.activity_id)
            rest = rests.get(scheduled.activity_id)
            target_date = _scheduled_date(snapshot, activity or rest, scheduled)
            if target_date != day["date"]:
                continue
            if activity is None:
                rows.append({**scheduled.model_dump(mode="json"), "date": day["date"],
                             "kind": "rest" if rest else "unknown", "title": "休息" if rest else scheduled.activity_id,
                             "item_id": None, "place": None, "origin": "system", "satisfies_items": [],
                             "satisfies_meals": [], "selected_vendor": None, "parent_activity_id": None,
                             "cost": {"amount_minor": 0, "unit": "item", "known": True}, "evidence": []})
                continue
            detail = snapshot["activity_details"][scheduled.activity_id]
            row = {**activity, **scheduled.model_dump(mode="json"), "date": day["date"], "title": detail["title"],
                   "place": snapshot["locations"].get(activity["loc_id"]), "visit_duration": detail.get("visit_duration"),
                   "selected_vendor": detail.get("selected_vendor"), "entry_only": activity["entry_only"]}
            if activity["kind"] == "session":
                row.update(session_id=detail["session_id"], schedule_basis=detail.get("schedule_basis", "dated"))
                if row["schedule_basis"] == "regular":
                    row.update(schedule_note=SHOW_NOTE, regular_rule_ids=detail["regular_rule_ids"],
                               regular_selection=detail["regular_selection"], program_id=detail["program_id"])
            slot = assigned_meal(scheduled, activity["satisfies_meals"], target_date, needs)
            row["satisfies_meals"] = [slot] if slot in needs else []
            rows.append(row)
        _daily_meal_notes(rows, needs, seen, previous_days, day["date"])
        dining = [row for row in rows if row.get("dining") or row["kind"] in ("meal", "food")]
        for row in dining:
            detail = snapshot["activity_details"][row["activity_id"]]
            # 一站吃几道菜时逐道给提醒（总纲第 6 节 VA1）。
            food_ids = detail.get("food_ids") or [detail.get("food_id")]
            named = len(food_ids) > 1
            notes = list(dict.fromkeys(f"{(facts.get('food', food_id) or {}).get('name', '') + '：' if named else ''}{note}"
                                       for food_id in food_ids for note in diet.dish_notes(facts.diet_labels(food_id)))) + diet.general_notes
            if notes:
                row["meal_note"] = "；".join(filter(None, [row.get("meal_note"), *notes]))
        for row in rows:
            detail = snapshot["activity_details"].get(row["activity_id"], {})
            duration = row.get("visit_duration")
            if row["kind"] != "park_visit" or not duration:
                continue
            children = [child for child in rows if child.get("parent_activity_id") == row["activity_id"]]
            has_projects = any(not is_in_park_meal_row(child) for child in children)
            if children and not has_projects:
                row["visit_duration"] = {**duration, "explanation": park_duration(row, children, meals_only=True)["explanation"]}
            if not detail.get("project_park") or duration["basis"] == "user":
                continue
            if has_projects and row.get("park_base_min"):
                row["visit_duration"] = park_duration(row, children)
            row["suggest_park_projects"] = not has_projects
        transfers = {(row["from_loc"], row["to_loc"]): row for row in snapshot["transfers"]
                     if (row.get("date") or snapshot["date"]) == day["date"]}
        start = None if is_open_endpoint(day["start"]["loc_id"]) else day["start"]
        end = None if is_open_endpoint(day["end"]["loc_id"]) else day["end"]
        legs, location, previous = [], start["loc_id"] if start else None, None
        departure = day["window_start"]
        for row in rows:
            if row.get("parent_activity_id") is not None or row["kind"] == "unknown":
                continue
            if row["kind"] == "rest":
                departure = row["end"]
                continue
            destination = row["loc_id"]
            if location is not None and location != destination:
                legs.append({"from_activity_id": previous, "to_activity_id": row["activity_id"],
                             "estimate": _leg_estimate(transfers.get((location, destination)), departure)})
            location, previous, departure = destination, row["activity_id"], row["end"]
        if end and location is not None and location != end["loc_id"]:
            legs.append({"from_activity_id": previous, "to_activity_id": None,
                         "estimate": _leg_estimate(transfers.get((location, end["loc_id"])), departure)})
        result.append({"date": day["date"], "activities": rows, "transfers": legs, "start": start, "end": end,
                       **({"diet_notes": diet.general_notes} if diet.general_notes and not dining else {}),
                       **({"overnight": stays[day["date"]]} if day["date"] in stays else {})})
    return result
