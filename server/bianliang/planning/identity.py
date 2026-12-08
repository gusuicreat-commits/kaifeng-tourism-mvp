"""Activity IDs and reuse during replanning.

Consumers in server/bianliang (paths relative to that directory):
- assistant/prompts/xiaobianliang.md: refers to the whole ID in stay extensions.
- itinerary/confirmation.py: looks up details and records the whole ID.
- itinerary/models.py: stores and indexes the whole ID for progress events.
- itinerary/progress.py: checks membership and groups events by whole ID.
- itinerary/schemas.py: validates and carries the whole ID.
- itinerary/view.py: joins progress, activities and transfers by whole ID.
- planner/contract.py: validates whole IDs and generates default-rest IDs.
- planner/scoring.py: indexes activities and solver variables by whole ID.
- planner/solver.py: joins options, rests, parents and results by whole ID.
- planning/costs.py: joins cost rules, activities and cost rows by whole ID.
- planning/free_time.py: looks up incoming transfers by whole ID.
- planning/lodging.py: checks whether the whole parent ID is absent.
- planning/multiday.py: merges details and filters commitment options by whole ID.
- planning/prepare.py: generates IDs here and links details and parents by whole ID.
- planning/presentation.py: joins activities, parents, rests and legs by whole ID.
- planning/replan.py: joins progress, commitments, candidate IDs and diffs by whole
  ID. Revision suffix and default-rest prefix parsing are delegated here.
- planning/review.py: validates activities, parents, meals and rests by whole ID.
- planning/service.py: joins costs, meals and outcomes by whole ID.
- planning/timing_notices.py: joins activity details and parents by whole ID.
- workflow/replanning.py: checks activity references and progress by whole ID.
- workflow/state.py: projects the whole ID into the assistant state.

Consumers in frontend/src/v2 (paths relative to that directory):
- components/CostsCard.vue: matches cost rows by whole ID.
- components/PlanDays.vue: wraps the whole ID for a timeline DOM lookup.
- components/PlanDetails.vue: looks up activity titles by whole ID.
- components/PlanDiff.vue: looks up diff rows by whole ID.
- components/ProgressActions.vue: passes the whole ID to the store.
- components/Timeline.vue: joins parents, transfers and notices by whole ID and
  wraps it for DOM IDs and Vue keys.
- components/TripMap.vue: emits the whole ID to jump to the timeline.
- store.ts: sends the whole ID in progress requests.
- tripMap.ts: uses the whole ID to join transfers and mark the next activity.
- types.ts: carries the whole ID in response and diff types.
"""

from collections import Counter
from copy import deepcopy
from datetime import date


def _opening_id(rule: dict, day: date) -> str:
    if rule["basis"] == "dated":
        return rule["rule_id"]
    return f"{rule['rule_id']}:{day.isoformat()}"


def visit_id(item_id: str, rule: dict, day: date) -> str:
    return f"visit:{item_id}:{_opening_id(rule, day)}"


def nested_visit_id(activity_id: str, parent_activity_id: str) -> str:
    return f"{activity_id}:in:{parent_activity_id}"


def entry_id(item_id: str, show_session_id: str, rule_id: str) -> str:
    return f"entry:{item_id}:{show_session_id}:{rule_id}"


def session_id(show_session_id: str, parent_activity_id: str | None) -> str:
    parent = parent_activity_id if parent_activity_id is not None else "standalone"
    return f"session:{show_session_id}:{parent}"


def eat_id(item_id: str, vendor_id: str, rule: dict, day: date, meal_name: str | None = None) -> str:
    identity = f"eat:{item_id}:{vendor_id}:{_opening_id(rule, day)}"
    return f"{identity}:{meal_name}" if meal_name else identity


def in_park_meal_id(need_id: str, parent_activity_id: str) -> str:
    return f"system:{need_id}:in_park:{parent_activity_id}"


def system_meal_id(need_id: str, vendor_id: str, rule_id: str, dish_id: str) -> str:
    return f"system:{need_id}:{vendor_id}:{rule_id}:{dish_id}"


def rest_id(index: int, day: date, *, multiday: bool) -> str:
    return f"rest:{day}:{index}" if multiday else f"rest:{index}"


def is_default_rest_id(identity: str) -> bool:
    return identity.startswith("rest:default:")


def explicit_rest_slot(identity: str) -> str:
    return identity.rsplit(":", 1)[-1].partition("#r")[0]


def _same_dish(old, dish_id, detail, details, previous_dishes):
    old_id = old["activity_id"]
    old_dish_id = (old.get("dining") or {}).get("dish_id") or previous_dishes.get(old_id)
    if old_dish_id and dish_id:
        return old_dish_id == dish_id
    old_food_id = details.get(old_id, {}).get("food_id")
    return not old_food_id or old_food_id == detail.get("food_id")


def previous_match(row, detail, original, details, mapping, matched_meal_ids, incoming_park_meals, previous_dishes):
    # Visits and basket food keep their identity when the same item and kind move.
    matches = [old for old in original if old.get("item_id") == row["item_id"] and old["kind"] == row["kind"]]
    if row["kind"] == "session":
        # One program can have several performances with different session IDs.
        matches = [old for old in matches
                   if details.get(old["activity_id"], {}).get("session_id") == detail.get("session_id")]
    elif row["kind"] == "food" and row["item_id"].startswith("vendor:"):
        matches = [old for old in matches if old["date"] == row["date"] and all(
            details.get(old["activity_id"], {}).get(key) == detail.get(key)
            for key in ("food_id", "opening_rule_id", "estimated_meal"))]
    elif row["kind"] == "meal" and (parent := row.get("parent_activity_id")):
        # Match the day's meal needs and remapped park, reserving incoming IDs for their own candidates.
        parent = mapping.get(parent, parent)
        matches = [old for old in matches if old["date"] == row["date"]
                   and old.get("parent_activity_id") == parent
                   and old.get("satisfies_meals") == row["satisfies_meals"]
                   and old["activity_id"] not in matched_meal_ids
                   and (old["activity_id"] == row["activity_id"] or old["activity_id"] not in incoming_park_meals)]
    elif row["kind"] == "meal":
        # Reuse the same day's meal at the same vendor, rule and dish if its old slot still fits.
        dish_id = (row.get("dining") or {}).get("dish_id")
        matches = [old for old in matches if old["date"] == row["date"] and not old.get("parent_activity_id")
                   and old["activity_id"] not in matched_meal_ids
                   and old.get("satisfies_meals") == row["satisfies_meals"]
                   and all(details.get(old["activity_id"], {}).get(key) == detail[key]
                           for key in ("vendor_id", "opening_rule_id"))
                   and row["earliest_start"] <= old["start"] < old["end"] <= row["latest_end"]
                   and (row["last_entry"] is None or old["start"] <= row["last_entry"])]
        matches = [old for old in matches if _same_dish(old, dish_id, detail, details, previous_dishes)]
    return next((old for old in matches if old["date"] == row["date"]), matches[0] if matches else None)


def _root(identity):
    # Inherited IDs can carry a revision (#rN) or day (@date) suffix that candidates' own IDs never have.
    return identity.split("@")[0].split("#r")[0] if identity else identity


def _likeness(row, detail, old, old_detail):
    """How close a candidate is to the confirmed activity it matches: same ID, then same parent (a show copied into
    each opening of its park), then same vendor, opening rule and meal."""
    return (_root(row["activity_id"]) == _root(old["activity_id"]),
            _root(row.get("parent_activity_id")) == _root(old.get("parent_activity_id")),
            sum(detail.get(key) == old_detail.get(key) for key in ("vendor_id", "opening_rule_id", "estimated_meal")))


def revised_id(identity: str, original: list[dict]) -> str:
    root = identity.split("#r")[0]
    highest = max((int(old["activity_id"].split("#r")[-1]) for old in original
                   if old["activity_id"].startswith(root + "#r")), default=0)
    return f"{root}#r{max(0, highest) + 1}"


def previous_activity_ids(activities, activity_details, original, previous_preparation, historical_ids):
    details = previous_preparation["activity_details"]
    previous_dishes = {row["activity_id"]: (row.get("dining") or {}).get("dish_id")
                       for row in previous_preparation.get("activities", []) if row["kind"] == "meal"}
    incoming_park_meals = {row["activity_id"] for row in activities if row["kind"] == "meal" and row.get("parent_activity_id")}
    matched_meal_ids = set()
    mapping = {}
    own_ids = {(row["activity_id"], row["date"]) for row in activities}
    heirs = {}
    for row in activities:
        # One confirmed visit, show or dish matches a candidate per opening rule, parent, vendor and meal. Only the
        # most alike candidate on each day keeps its ID; an ID a candidate already carries stays with that candidate.
        if row["kind"] != "meal" and (old := previous_match(row, activity_details[row["activity_id"]], original, details,
                                                           mapping, matched_meal_ids, incoming_park_meals, previous_dishes)):
            key = (old["activity_id"], row["date"])
            if old["activity_id"] != row["activity_id"] and key in own_ids:
                continue
            rank = _likeness(row, activity_details[row["activity_id"]], old, details.get(old["activity_id"], {}))
            if key not in heirs or rank > heirs[key][0]:
                heirs[key] = (rank, row["activity_id"])
    heir_ids = {identity for _, identity in heirs.values()}
    for row in activities:
        before = row["activity_id"]
        if row["kind"] != "meal" and before not in heir_ids:
            continue
        old = previous_match(row, activity_details[before], original, details, mapping,
                             matched_meal_ids, incoming_park_meals, previous_dishes)
        if old is None:
            continue
        identity = old["activity_id"]
        if row["kind"] == "meal":
            matched_meal_ids.add(identity)
        mapping[before] = revised_id(identity, original) if identity in historical_ids else identity
    return mapping


def distinguish_duplicate_ids(activities, activity_details, mapping):
    # Candidates on different days may all inherit the same confirmed ID.
    counts = Counter(mapping.get(row["activity_id"], row["activity_id"]) for row in activities)
    stable_ids = {}
    old_details = deepcopy(activity_details)
    for row in activities:
        before = row["activity_id"]
        stable = after = mapping.get(before, before)
        if counts[after] > 1:
            after += f"@{row['date']}"
            mapping[before] = after
        row["activity_id"] = after
        stable_ids[after] = stable
        activity_details[after] = old_details[before]
    return stable_ids
