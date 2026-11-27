from bianliang.planner.park_time import breakdown, per_move_minutes
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import sourced_closure
from bianliang.planning.facts import usable
from bianliang.planning.visit_durations import estimate

PARK_TYPES = {"scenic", "night_visit", "large_scenic", "theme_park"}


def ancestor_park(facts, place_id, *, closed_on=None):
    visited = set()
    while place_id and place_id not in visited:
        visited.add(place_id)
        place = facts.get("place", place_id)
        if not usable(place) and (closed_on is None or not sourced_closure(facts, "place", place_id, closed_on)):
            return None
        if place["place_type"] in PARK_TYPES:
            return place
        place_id = place.get("parent_place_id")
    return None


def project_parks(facts, entries):
    result = {}
    for entry in entries:
        item = facts.get("catalog", entry["item_id"])
        if entry["priority"] == "backup" or not usable(item):
            continue
        if item["item_type"] == "program":
            program = facts.get("program", item["program_id"])
            parent_id = program["place_id"] if usable(program) else None
        elif item["item_type"] == "place":
            place = facts.get("place", item["place_id"])
            parent_id = place.get("parent_place_id") if usable(place) else None
        else:
            continue
        if park := ancestor_park(facts, parent_id):
            result[entry["item_id"]] = park["place_id"]
    return result


def empty_park_estimate(duration):
    limit = POLICY.empty_park_max_min
    if duration["max"] <= limit:
        return duration
    return {**duration, **{key: min(duration[key], limit) for key in ("minutes", "min", "max")},
            "capped": True,
            "explanation": "未选园内项目，参考游览时长按最多 4 小时安排。"}


def park_estimate(base, projects, minutes, empty):
    project_minutes = [project["end"] - project["start"] for project in projects]
    stay = breakdown(minutes, base, empty, project_minutes)
    parts = [f"入园 {stay.base} 分钟"]
    for project, duration in zip(projects, project_minutes):
        label = "节目" if project["kind"] == "session" else "景点"
        parts.append(f"{label} {duration} 分钟")
    moves = len(projects) - 1
    if stay.transition:
        parts.append(f"移动 {per_move_minutes()} 分钟 × {moves}（估计值，无路网依据）")
    if stay.wait > 0:
        parts.append(f"等候 {stay.wait} 分钟")
    hours, remainder = divmod(minutes, 60)
    total = f"{hours} 小时" if hours else ""
    if remainder or not total:
        total = f"{total} {remainder} 分钟".strip()
    return estimate(minutes, "park_projects", f"按你选的 {len(projects)} 个项目估算：{' + '.join(parts)} ≈ {total}。")
