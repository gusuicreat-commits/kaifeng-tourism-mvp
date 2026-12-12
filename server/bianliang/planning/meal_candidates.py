from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import TYPE_CHECKING

from bianliang.content.opening import opening_identity
from bianliang.planner.contract import Activity, MealNeed
from bianliang.planner.meals import serves_meal
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import available_supply
from bianliang.planning.costs import in_park_dining_cost
from bianliang.planning.facts import reference_eligible, usable
from bianliang.planning.identity import in_park_meal_id, system_meal_id
from bianliang.planning.meal_rankings import SPICY, dish_identity, likes_spicy, ranked_dishes
from bianliang.planning.meals import MEAL_LABELS, authorized_meals
from bianliang.planning.visit_durations import matches_meal
from bianliang.providers.coordinates import distance_m, gcj02_point

if TYPE_CHECKING:
    from bianliang.planning.prepare import Preparation


# 开封鼓楼一带的 GCJ-02 参考点（经度、纬度），仅在当天无锚点时用于门店排序。
KAIFENG_CENTER_GCJ02 = (114.3536, 34.7925)


def day_anchors(preparation, value, *, this_day_only=False):
    """从篮子景点、门店和已定位的起终点取锚点。筛顺路店或两端均不固定时只取当天的项目。"""
    anchors = []
    excluded = set()
    if this_day_only or all(preparation.document.get(name, {}).get("state") == "unlimited"
                            for name in ("start_point", "end_point")):
        assigned = value(preparation.document, "day_assignments", {})
        excluded.update(item for item, day in assigned.items() if day != str(preparation.day))
        excluded.update(preparation.booked_elsewhere)
    for entry in preparation.entries:
        if entry["priority"] == "backup" or entry["item_id"] in excluded:
            continue
        item = preparation.facts.get("catalog", entry["item_id"])
        if item and item["item_type"] in ("place", "vendor"):
            row = item if item["item_type"] == "place" else preparation.facts.get("vendor", item["vendor_id"])
            place = preparation.facts.get("place", row["place_id"]) if reference_eligible(row) else None
            if reference_eligible(place):
                point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"])
                if point:
                    anchors.append(point)
    for name in ("start_point", "end_point"):
        endpoint = value(preparation.document, name)
        if not endpoint:
            continue
        place = preparation.facts.get("place", endpoint.get("place_id"))
        if place is not None and not reference_eligible(place):
            continue
        point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"]) if place else gcj02_point(
            endpoint.get("lon"), endpoint.get("lat"), endpoint.get("coordinate_system"))
        if point:
            anchors.append(point)
    return anchors or [KAIFENG_CENTER_GCJ02]


def _unavailable_ranking(preparation, meal, list_name, rank, dish, vendor_id=None):
    preparation.assumptions.append({
        "code": "meal_ranking_entry_unavailable", "meal": meal["meal"], "list": list_name,
        "rank": rank, "dish": dish.name, "food_id": dish.food_id, "vendor_id": vendor_id,
    })


def _ranked_supplies(preparation, dish):
    if dish.vendors:
        return [(vendor_id, None) for vendor_id in dish.vendors]
    return [(row["vendor_id"], row) for row in preparation.facts.find("supply", food_id=dish.food_id)
            if available_supply(preparation.facts, row, preparation.day)]


def _ranked_vendor(preparation, vendor_id, meal, diet_issues):
    vendor = preparation.facts.get("vendor", vendor_id)
    place = preparation.facts.get("place", vendor.get("place_id")) if usable(vendor) else None
    if not (usable(place) and vendor_id not in preparation.backup_vendors
            and serves_meal(vendor["meal_periods"], meal["meal"]) and not diet_issues(preparation.document, vendor)):
        return None
    rules = [row for row in preparation.opening_rules(place["place_id"])
             if max(row[1], meal["start"]) + meal["stay_min"] <= min(row[2], meal["end"])
             and (row[3] is None or max(row[1], meal["start"]) <= row[3])]
    return (place, rules) if rules else None


def basket_dish_ids(entries, catalog):
    return {dish_identity(item["food_id"], item["title"]) for entry in entries
            if (item := catalog.get(entry["item_id"])) and item["item_type"] == "food"}


def basket_visit_fits_meal(meal, opens, closes, last, duration_min, *, basis, estimated_meal):
    if basis == "meal_default" and estimated_meal != meal["meal"]:
        return False
    start = max(opens, meal["start"])
    return (meal["stay_min"] <= duration_min <= min(closes, meal["end"]) - start
            and (last is None or start <= last))


def _available_ranked_candidates(preparation, meal, *, value, diet_issues):
    anchors = day_anchors(preparation, value)
    candidates = {}
    diet_excluded = False
    spicy = likes_spicy(value(preparation.document, "taste_preferences", []))
    no_spice = (preparation.document.get("spiciness", {}).get("strength") == "hard"
                and value(preparation.document, "spiciness", {}).get("max") == "none")
    for rank, (list_name, dish) in enumerate(ranked_dishes(meal["meal"], spicy), 1):
        if dish.food_id and not usable(preparation.facts.get("food", dish.food_id)):
            _unavailable_ranking(preparation, meal, list_name, rank, dish)
            continue
        if dish.food_id in preparation.backup_foods or (list_name == SPICY and no_spice):
            continue
        dish_id = dish_identity(dish.food_id, dish.name)
        for vendor_id, supply in _ranked_supplies(preparation, dish):
            if not usable(preparation.facts.get("vendor", vendor_id)):
                _unavailable_ranking(preparation, meal, list_name, rank, dish, vendor_id)
                continue
            key = (vendor_id, dish_id)
            if key in candidates:
                continue
            option = _ranked_vendor(preparation, vendor_id, meal, diet_issues)
            if not option:
                continue
            if preparation.diet.excludes(preparation.facts.diet_labels(dish.food_id)):
                diet_excluded = True
                continue
            place, rules = option
            point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"])
            distance = min(distance_m(point, anchor) for anchor in anchors) if point else float("inf")
            candidates[key] = (rank, distance, vendor_id, place, rules, list_name, dish, supply)
    return candidates, diet_excluded


def _ranked_candidates(preparation, meal, *, value, diet_issues, basket_dishes, occupied_dishes):
    candidates, diet_excluded = _available_ranked_candidates(preparation, meal, value=value, diet_issues=diet_issues)
    by_dish, best_by_vendor = defaultdict(list), {}
    for key, candidate in candidates.items():
        vendor_id, dish_id = key
        by_dish[dish_id].append(key)
        priority = (dish_id in basket_dishes, candidate[0])
        if vendor_id not in best_by_vendor or priority < best_by_vendor[vendor_id][0]:
            best_by_vendor[vendor_id] = (priority, key)
    used_dishes = basket_dishes | occupied_dishes
    unused = [dish_id for dish_id in by_dish if dish_id not in used_dishes]
    fallback = [dish_id for dish_id in by_dish if dish_id in basket_dishes]
    ranked = [key for dish_id in (unused + fallback)[:POLICY.meal_ranked_limit]
              for key in sorted(by_dish[dish_id], key=lambda key: (candidates[key][1], key[0]))[
                  :POLICY.meal_ranked_vendors_per_dish]]
    nearby = sorted((key for _, key in best_by_vendor.values()),
                    key=lambda key: (candidates[key][1], candidates[key][0], key[0]))
    kept = dict.fromkeys([*ranked, *nearby[:POLICY.meal_nearby_limit]])
    vendors = {vendor_id for vendor_id, _ in kept}
    for key in nearby:
        if len(vendors) >= POLICY.meal_min_vendors:
            break
        if key[0] not in vendors:
            kept[key] = None
            vendors.add(key[0])
    preparation.assumptions.append({
        "code": "meal_candidates_pruned", "meal": meal["meal"],
        "available": len(candidates), "available_vendors": len(best_by_vendor),
        "kept": len(kept), "vendors": len(vendors), "ranked_limit": POLICY.meal_ranked_limit,
        "ranked_vendors_per_dish": POLICY.meal_ranked_vendors_per_dish, "nearby_limit": POLICY.meal_nearby_limit,
        "min_vendors": POLICY.meal_min_vendors,
        "detail": "按菜取未入篮且未占用的榜单前五道，不足用篮内菜补齐，每道取距当日锚点最近的两家可用店。"
                  "另按店取最近的三家榜单店，优先配排名最高的篮外菜，无篮外菜则配最高排名菜。"
                  "按店菜组合去重，不足六家不同店按距离补店，直到六家或用尽。",
    })
    return [candidates[key] for key in kept], diet_excluded


def _in_park_meal_note(names, cost):
    note = f"园内就餐：{names}"
    if cost["known"]:
        dining = cost["in_park_dining"]
        low, high = (Decimal(dining[key]).scaleb(-2).normalize() for key in
                     ("min_per_person_minor", "max_per_person_minor"))
        amount = f"{low:f}–{high:f}" if low != high else f"{low:f}"
        note += f"，园内餐厅人均约 {amount} 元"
    return f"{note}（园内餐饮营业时间未收录，以现场为准）"


def _in_park_meals(preparation, need, diet_issues):
    if diet_issues(preparation.document, {}):
        return False
    for place_id, parks in preparation.parks.items():
        facilities = sorted(
            (row for row in preparation.facts.find("facility", place_id=place_id) if usable(row)
             and (row.get("category") == "food" or (row.get("description") or "").startswith("food；"))),
            key=lambda row: row["facility_id"],
        )
        if not facilities:
            continue
        names = "、".join(row["name"] for row in facilities)
        evidence = [ref for row in facilities for ref in preparation.facts.reference("facility", row["facility_id"])]
        cost = in_park_dining_cost(preparation.facts, facilities, preparation.day,
                                  preparation.document["party"]["value"]["size"])
        evidence.extend(ref for identity in cost.get("price_rule_ids", ())
                        for ref in preparation.facts.reference("price_rule", identity))
        detail = {"in_park_dining_cost": cost} if cost["known"] else {}
        for park in parks:
            if park.entry_only:
                continue
            start = max(need.window_start, park.earliest_start)
            end = min(need.window_end, park.latest_end)
            if end - start < need.stay_min:
                continue
            if preparation.diet.excludes(None):
                return True
            preparation.add(Activity(
                activity_id=in_park_meal_id(need.need_id, park.activity_id), kind="meal", item_id=None,
                satisfies_items=[], satisfies_meals=[need.need_id], loc_id=park.loc_id,
                parent_activity_id=park.activity_id, earliest_start=start, latest_end=end,
                duration_min=need.stay_min, origin="system", evidence=evidence,
                cost={"reason": "in_park_dining_price_missing"},
                meal_note=_in_park_meal_note(names, cost),
            ), title=MEAL_LABELS[need.meal], place_id=place_id, **detail)
    return False


def add_meal_candidates(preparation: Preparation, *, value, diet_issues, basket_dishes, occupied_dishes):
    effective = {meal["meal"]: meal for meal in preparation.effective_meals}
    for authorized in authorized_meals(preparation.document, preparation.day):
        meal = effective.get(authorized["meal"], authorized)
        need_id = f"meal:{preparation.day.isoformat()}:{meal['meal']}"
        need = MealNeed(need_id=need_id, date=preparation.day, meal=meal["meal"], stay_min=meal["stay_min"],
                        window_start=meal["start"], window_end=meal["end"], required=meal["required"])
        preparation.meal_needs.append(need)
        if meal["meal"] not in effective:
            continue
        for activity in preparation.activities:
            detail = preparation.details[activity.activity_id]
            vendor = preparation.facts.get("vendor", detail.get("vendor_id"))
            if (vendor and activity.origin == "basket" and matches_meal(vendor, activity.item_id, detail.get("food_id"), meal)
                    and basket_visit_fits_meal(meal, activity.earliest_start, activity.latest_end, activity.last_entry,
                                              activity.duration_min, basis=(detail.get("visit_duration") or {}).get("basis"),
                                              estimated_meal=detail.get("estimated_meal"))):
                activity.satisfies_meals.append(need_id)
        candidates, ranked_excluded = _ranked_candidates(preparation, meal, value=value, diet_issues=diet_issues,
                                                         basket_dishes=basket_dishes, occupied_dishes=occupied_dishes)
        for rank, _, vendor_id, place, rules, list_name, dish, supply in candidates:
            dish_id = dish_identity(dish.food_id, dish.name)
            # 按门店记的付款也能抵这顿系统补饭（如素材篮里作备选的店，总纲第 6 节 VA1）。
            stores = [row["item_id"] for row in preparation.facts.find("catalog", item_type="vendor", vendor_id=vendor_id)
                      if row.get("publish_status", "published") == "published"]
            for rule, opens, closes, last in rules:
                evidence = preparation.facts.reference("vendor", vendor_id) + preparation.facts.opening_references(rule)
                if dish.food_id:
                    evidence += preparation.facts.reference("food", dish.food_id)
                if supply:
                    evidence += preparation.facts.reference("supply", supply["supply_id"])
                preparation.add(Activity(
                    activity_id=system_meal_id(need_id, vendor_id, rule["rule_id"], dish_id), kind="meal", item_id=None,
                    satisfies_items=[], satisfies_meals=[need_id], loc_id=preparation.location(place["place_id"]),
                    earliest_start=opens, latest_end=closes, last_entry=last, duration_min=need.stay_min, origin="system",
                    evidence=evidence, dining={"vendor_id": vendor_id, "dish_id": dish_id},
                    meal_pick={"list": list_name, "rank": rank, "dish": dish.name},
                ), title=place["name"], place_id=place["place_id"], vendor_id=vendor_id, food_id=dish.food_id,
                    supply_id=supply["supply_id"] if supply else None, **opening_identity(rule),
                    selected_vendor={"vendor_id": vendor_id, "place_id": place["place_id"], "title": place["name"]},
                    **({"payment_item_id": min(stores)} if stores else {}))
        park_excluded = _in_park_meals(preparation, need, diet_issues)
        if not any(need_id in a.satisfies_meals for a in preparation.activities):
            diet_gap = ranked_excluded or park_excluded or need.meal in preparation.diet_rejected_basket_meals
            if diet_gap:
                need.required = False
            preparation.gap("meal_vendor", "diet_no_verified_dish" if diet_gap else "no_usable_meal_vendor",
                            blocking=False, meal=meal["meal"])
