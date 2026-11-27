from datetime import date

from bianliang.planner.contract import DiningIdentity, ScheduledActivity, is_in_park_meal_row
from bianliang.planner.meals import dining_repeat_keys
from bianliang.planner.park_time import breakdown
from bianliang.planning.lodging import planned_stay
from bianliang.planning.meals import MEAL_LABELS
from bianliang.planning.park_durations import park_estimate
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


def _remember_dining(seen, keys, day):
    for key in keys:
        if seen.get(key) is None:
            seen[key] = day


def _meal_note(seen, keys, dish):
    for key in keys:
        if key not in seen:
            continue
        previous_day = seen[key]
        if key[0] == "pair":
            day = date.fromisoformat(previous_day) if previous_day else None
            when = f"在{day.month}月{day.day}日" if day else ""
            return f"{dish}{when}已在这家店安排过（附近可选门店不足）"
        if key[0] == "dish":
            return f"{dish}行程里已有，换一家店尝尝"
        return f"这家店行程里已去过，这次推荐{dish}"
    return None


def _scheduled_date(snapshot, activity, scheduled):
    return (activity or {}).get("date") or str(scheduled.date or snapshot["date"])


def _daily_meal_notes(rows, needs, seen, day):
    dining = [row for row in rows if row.get("dining")]
    for index, row in enumerate(dining):
        ranked = row.get("meal_pick")
        if ranked:
            keys = dining_repeat_keys(DiningIdentity.model_validate(row["dining"]))
            row["meal_note"] = _meal_note(seen, keys, ranked["dish"])
            _remember_dining(seen, keys, day)
        slots = row["satisfies_meals"]
        if not slots:
            continue
        peers = dining[:index] if ranked else (other for other in dining if other is not row)
        other_slot = next((slot for other in peers if other["dining"]["vendor_id"] == row["dining"]["vendor_id"]
                           for slot in other["satisfies_meals"] if any(own != slot for own in slots)), None)
        if other_slot is not None:
            label = MEAL_LABELS[needs[other_slot]["meal"]]
            row["meal_note"] = f"与当天{label}同一家店（附近可选门店不足）"


def candidate_days(snapshot, schedule):
    activities = {row["activity_id"]: row for row in snapshot["activities"]}
    rests = {row["rest_id"]: row for row in snapshot["planner_input"]["rests"]}
    days = snapshot["planner_input"].get("days") or [snapshot["planner_input"]["day"]]
    needs = {row["need_id"]: row for row in snapshot["planner_input"].get("meal_needs", [])}
    scheduled_rows = [ScheduledActivity.model_validate(row) for row in schedule]
    seen = {}
    for dining in snapshot["planner_input"].get("occupied_dining", []):
        keys = dining_repeat_keys(DiningIdentity(vendor_id=dining["vendor_id"], dish_id=dining.get("dish_id")))
        _remember_dining(seen, keys, dining.get("date"))
    for scheduled in scheduled_rows:
        activity = activities.get(scheduled.activity_id)
        if activity and activity["origin"] == "basket" and activity.get("dining"):
            keys = dining_repeat_keys(DiningIdentity.model_validate(activity["dining"]))
            _remember_dining(seen, keys, _scheduled_date(snapshot, activity, scheduled))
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
            row["satisfies_meals"] = [identity for identity in activity["satisfies_meals"] if identity in needs
                                     and needs[identity]["date"] == target_date
                                     and scheduled.start >= needs[identity]["window_start"]
                                     and scheduled.end <= needs[identity]["window_end"]
                                     and scheduled.end - scheduled.start >= needs[identity]["stay_min"]]
            rows.append(row)
        _daily_meal_notes(rows, needs, seen, day["date"])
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
        legs, location, previous = [], day["start"]["loc_id"], None
        for row in [row for row in rows if row.get("parent_activity_id") is None and row["kind"] not in ("rest", "unknown")]:
            destination = row["loc_id"]
            if location != destination:
                legs.append({"from_activity_id": previous, "to_activity_id": row["activity_id"],
                             "estimate": transfers.get((location, destination))})
            location, previous = destination, row["activity_id"]
        destination = day["end"]["loc_id"]
        if location != destination:
            legs.append({"from_activity_id": previous, "to_activity_id": None, "estimate": transfers.get((location, destination))})
        result.append({"date": day["date"], "activities": rows, "transfers": legs, "start": day["start"], "end": day["end"],
                       **({"overnight": stays[day["date"]]} if day["date"] in stays else {})})
    return result
