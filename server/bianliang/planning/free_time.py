import logging
from datetime import date

from sqlalchemy import select

from bianliang.content.diet import DishDiet
from bianliang.content.opening import REGULAR_NOTE
from bianliang.jobs.errors import error_trace
from bianliang.planner.meals import serves_meal
from bianliang.planner.policy import MEAL_SUGGESTIONS
from bianliang.planning.availability import available_on, available_supply, opening_window
from bianliang.planning.facts import Facts
from bianliang.planning.meal_rankings import dish_identity
from bianliang.planning.meals import effective_meals
from bianliang.planning.park_durations import ancestor_park
from bianliang.planning.prepare import SPICINESS, clock_minute, diet_issues, value
from bianliang.planning.visit_durations import data_estimate, place_estimate, vendor_estimate
from bianliang.providers.coordinates import distance_m, gcj02_point
from bianliang.workspace.models import BasketItem

MIN_FREE_MINUTES = 90
MAX_DISTANCE_M = 3000
MAX_PER_GAP = 2
MAX_PER_DAY = 3
SHORT_GAP_MINUTES = 120
PLACE_TYPES = {"scenic", "large_scenic", "theme_park", "museum", "night_visit", "night_market",
               "street", "historic_street", "pedestrian_street", "district"}
PLACE_LABELS = {"night_market": "夜市", "night_visit": "夜游景点", "museum": "博物馆", "district": "街区",
                "street": "街区", "historic_street": "街区", "pedestrian_street": "街区"}
LOGGER = logging.getLogger(__name__)


def free_periods(day, window):
    legs = {leg["to_activity_id"]: leg["estimate"] for leg in day["transfers"]}
    if any(estimate is None for estimate in legs.values()):
        return []
    rows = [row for row in day["activities"] if row.get("parent_activity_id") is None]
    cursor, previous = window["window_start"], day["start"]
    periods = []
    if day["end"] is not None:
        rows.append({"activity_id": None, "start": window["window_end"], "place": day["end"]})
    else:
        # 末站之后即结束，即使最后还排有原地休息，也不在这段时间推荐新地点。
        while rows and (rows[-1].get("kind") == "rest" or not rows[-1].get("place")):
            rows.pop()
    for row in rows:
        row_start = row["start"]
        if previous is not None and row_start >= window["window_start"]:
            end = min(row_start, window["window_end"]) - legs.get(row["activity_id"], {}).get("minutes", 0)
            if end - cursor >= MIN_FREE_MINUTES:
                periods.append((cursor, end, previous, row.get("place")))
        cursor = max(cursor, row.get("end", window["window_end"]))
        previous = row.get("place") or previous
    return periods


def point(place):
    return gcj02_point(place.get("lon", place.get("longitude")), place.get("lat", place.get("latitude")),
                       place.get("coordinate_system")) if place else None


def nearby(place, anchors):
    position = point(place)
    if position is None:
        return None
    distances = [(distance_m(position, coords), anchor["label"]) for anchor in anchors
                 if (coords := point(anchor)) is not None]
    closest = min(distances, default=None)
    return closest if closest and closest[0] <= MAX_DISTANCE_M else None


def food_matches(document, item, vendor):
    if diet_issues(document, vendor):
        return False
    spicy = value(document, "spiciness")
    actual = vendor.get("spiciness")
    if spicy and ((actual is not None and SPICINESS[actual] > SPICINESS[spicy["max"]])
                  or (item["item_type"] == "food" and document["spiciness"].get("strength") == "hard")):
        return False
    tags = {tag.strip().casefold() for tag in vendor.get("taste_tags", [])}
    tastes = {tag.strip().casefold() for tag in value(document, "taste_preferences", [])}
    return not tastes or bool(tags & tastes)


def meal_intervals(document, day, vendor):
    authorized = {row["meal"] for row in effective_meals(document, day)}
    for name, default in MEAL_SUGGESTIONS.items():
        if name not in authorized and serves_meal(vendor.get("meal_periods", []), name):
            window = default["window"]
            yield clock_minute(window["start"]), clock_minute(window["end"])


def catalog_options(facts, document, day, excluded, occupied, occupied_dining):
    diet = DishDiet(document)
    vendors = {row["vendor_id"] for row in occupied_dining}
    dishes = {row["dish_id"] for row in occupied_dining if row.get("dish_id")}
    for item in facts.rows["catalog"].values():
        if item["item_id"] in excluded or not available_on(item, day):
            continue
        kind = item["item_type"]
        if kind == "place":
            place = facts.get("place", item["place_id"])
            if (available_on(place, day) and place["place_type"] in PLACE_TYPES
                    and place["place_id"] not in occupied and not ancestor_park(facts, place.get("parent_place_id"))):
                yield item, place, None, None, place_estimate(place, {}), False
        elif kind in {"food", "vendor"}:
            if diet.excludes(facts.diet_labels(item.get("food_id"))):
                continue
            if kind == "food" and (not available_on(facts.get("food", item["food_id"]), day)
                                   or dish_identity(item["food_id"], item["title"]) in dishes):
                continue
            supplies = facts.find("supply", food_id=item["food_id"]) if kind == "food" else [None]
            for supply in supplies:
                if supply and not available_supply(facts, supply, day):
                    continue
                vendor_id = supply["vendor_id"] if supply else item["vendor_id"]
                vendor = facts.get("vendor", vendor_id)
                place = facts.get("place", vendor["place_id"]) if available_on(vendor, day) else None
                if (available_on(place, day) and place["place_id"] not in occupied
                        and vendor_id not in excluded and vendor_id not in vendors and food_matches(document, item, vendor)
                        and not ancestor_park(facts, place.get("parent_place_id"))):
                    fallback = vendor_estimate(vendor, place)
                    yield item, place, vendor, supply, data_estimate(place) or fallback, fallback["minutes"] == 20


def dated_options(facts, document, day, excluded, occupied, occupied_dining):
    for item, place, vendor, supply, duration, snack in catalog_options(facts, document, day, excluded, occupied, occupied_dining):
        for rule in facts.opening(place["place_id"], day):
            hours = opening_window(facts, rule, day)
            if not hours:
                continue
            meal_windows = list(meal_intervals(document, day, vendor)) if vendor and not snack else [(0, 1440)]
            evidence = facts.opening_references(rule)
            if supply:
                evidence += facts.reference("supply", supply["supply_id"])
            yield item, place, vendor, supply, duration, snack, rule, hours, meal_windows, evidence


def nearby_candidates(options, period):
    start, end, previous, following = period
    candidates = []
    for item, place, vendor, supply, duration, snack, rule, hours, meal_windows, evidence in options:
        identity = item["item_id"]
        match = nearby(place, (previous, following))
        if match is None:
            continue
        opens, closes, last_entry = hours
        for meal_start, meal_end in meal_windows:
            visit_start = max(start, opens, meal_start)
            if (visit_start + duration["minutes"] <= min(end, closes, meal_end)
                    and (last_entry is None or visit_start <= last_entry)):
                break
        else:
            continue
        distance, anchor = match
        category = ("小吃 / 饮品" if snack else "正餐") if vendor else PLACE_LABELS.get(place["place_type"], "景点")
        info = {"item_id": identity, "item_type": item["item_type"], "title": item["title"],
                "category_label": category, "place_id": place["place_id"], "venue": place["name"] if vendor else None,
                "distance_m": round(distance), "anchor": anchor, "opening": {"start": opens, "end": closes,
                "last_entry": last_entry, "basis": rule["basis"], "evidence": evidence,
                "note": REGULAR_NOTE if rule["basis"] == "regular" else "依据当日营业资料。"},
                "visit_duration": duration, "supply_note": "根据门店供应资料，实际供应请核实。" if supply else None,
                "reason": f"从{anchor}过去较近，开放时段能容纳建议的停留时间。"}
        completeness = (rule["basis"] == "regular", duration["basis"] != "data")
        rank = (end - start <= SHORT_GAP_MINUTES and not snack, distance, completeness, identity, place["place_id"], opens)
        candidates.append((rank, info))
    return sorted(candidates, key=lambda row: row[0])


def nearby_items(candidates, seen, limit, best_food):
    items = []
    venues = set()
    for _, info in candidates:
        if info["item_id"] in seen or info["place_id"] in venues:
            continue
        if info["item_type"] == "food" and best_food[info["item_id"]][1] != info["place_id"]:
            continue
        seen.add(info["item_id"])
        venues.add(info["place_id"])
        items.append(info)
        if len(items) == limit:
            break
    return items


def suggestions(day, window, facts, document, excluded, occupied_dining=()):
    periods = free_periods(day, window)
    if not periods:
        return []
    occupied = {row["place"]["place_id"] for row in day["activities"] if row.get("place")}
    dining = [row["dining"] for row in day["activities"] if row.get("dining")]
    options = list(dated_options(facts, document, date.fromisoformat(day["date"]), excluded, occupied,
                                 [*occupied_dining, *dining]))
    candidates = [nearby_candidates(options, period) for period in periods]
    best_food = {}
    for choices in candidates:
        for rank, info in choices:
            identity = info["item_id"]
            if info["item_type"] == "food" and (identity not in best_food or rank < best_food[identity][0]):
                best_food[identity] = (rank, info["place_id"])
    result, seen = [], set()
    for period, choices in zip(periods, candidates):
        start, end, _, _ = period
        items = nearby_items(choices, seen, min(MAX_PER_GAP, MAX_PER_DAY - len(seen)), best_food)
        if items:
            result.append({"date": day["date"], "start": start, "end": end, "minutes": end - start, "items": items})
        if len(seen) >= MAX_PER_DAY:
            break
    return result


def annotate_days(session, days, snapshot, input_snapshot):
    problem = snapshot["planner_input"]
    windows = {row["date"]: row for row in problem.get("days") or [problem["day"]]}
    days_with_windows = [day for day in days if day["date"] in windows]
    by_date = {}
    try:
        with session.begin_nested():
            if any(free_periods(day, windows[day["date"]]) for day in days_with_windows):
                excluded = set(session.scalars(select(BasketItem.item_id).where(BasketItem.trip_id == input_snapshot.trip_id)))
                facts = Facts(snapshot["available_facts"] if "available_facts" in snapshot else snapshot["facts"])
                for item_id in tuple(excluded):
                    item = facts.get("catalog", item_id)
                    if item and item["item_type"] == "vendor":
                        excluded.add(item["vendor_id"])
                dining = [row["dining"] for day in days for row in day["activities"] if row.get("dining")]
                dining.extend(problem.get("occupied_dining", []))
                by_date = {day["date"]: suggestions(day, windows[day["date"]], facts, input_snapshot.requirement_document, excluded, dining)
                           for day in days_with_windows}
    except Exception as error:
        LOGGER.warning("Optional free-time suggestions unavailable\n%s", error_trace(error))
    for day in days_with_windows:
        day["free_time_suggestions"] = by_date.get(day["date"], [])
