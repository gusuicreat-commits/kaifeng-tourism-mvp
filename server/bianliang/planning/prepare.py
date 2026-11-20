from copy import deepcopy
from datetime import date

from bianliang.content.opening import opening_identity
from bianliang.planner.contract import Activity, Day, Interest, Location, MealNeed, PlannerInput, Rest, Transfer
from bianliang.planner.meals import serves_meal
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import available_supply, dated_minute, opening_window, session_window
from bianliang.planning.facts import Facts, usable
from bianliang.planning.meal_rankings import SPICY, dish_identity, likes_spicy, ranked_dishes
from bianliang.planning.meals import MEAL_LABELS, authorized_meals, clock_minute, daily_window, effective_meals
from bianliang.planning.park_durations import PARK_TYPES, ancestor_park, empty_park_estimate, project_parks
from bianliang.planning.show_durations import ShowDurations
from bianliang.planning.transfers import Gap, TransferProvider
from bianliang.planning.visit_durations import data_estimate, matches_meal, meal_estimate, place_estimate, user_estimate, vendor_estimate
from bianliang.providers.coordinates import distance_m, gcj02_point

SPICINESS = {"none": 0, "mild": 1, "hot": 2}


def value(document, field, default=None):
    condition = document.get(field, {})
    return condition.get("value") if condition.get("state") == "value" else default


def session_preference(document, item_id, day):
    preference = value(document, "session_preferences", {}).get(item_id)
    if preference and preference["date"] in (None, day.isoformat()):
        return preference
    return None


def in_session_window(preference, start):
    return start is not None and clock_minute(preference["window"]["start"]) <= start < clock_minute(preference["window"]["end"])


def diet_issues(document, vendor):
    issues = []
    spicy = value(document, "spiciness")
    if spicy and document["spiciness"].get("strength") == "hard":
        actual = vendor.get("spiciness")
        if actual is None or SPICINESS[actual] > SPICINESS[spicy["max"]]:
            issues.append("spiciness_unverified" if actual is None else "spiciness_exceeded")
    if value(document, "dietary_exclusions") and document["dietary_exclusions"].get("strength") == "hard":
        # Taste tags do not establish the absence of allergens or other hard exclusions.
        issues.append("dietary_exclusions_unverified")
    return issues


class Preparation:
    def __init__(self, snapshot_id, entries, document, groups, day, rows, provider, model_estimates=None, show_estimates=None):
        self.snapshot_id, self.entries, self.document = snapshot_id, entries, deepcopy(document)
        self.groups, self.day, self.facts, self.provider = groups, day, Facts(rows), provider
        self.model_estimates = model_estimates or {}
        self.show_durations = ShowDurations(self.facts, show_estimates)
        self.projects = project_parks(self.facts, entries)
        self.activities: list[Activity] = []
        self.details, self.locations, self.outcomes = {}, {}, {}
        self.gaps, self.assumptions, self.meal_needs, self.rests, self.transfers = [], [], [], [], []
        self.gap_keys = {}
        self.interests = []
        self.parks = {}
        self.effective_meals = effective_meals(self.document, self.day)
        self.entries_by_item = {entry["item_id"]: entry for entry in entries}
        self.backup_vendors = {
            item["vendor_id"] for entry in entries if entry["priority"] == "backup"
            if (item := self.facts.get("catalog", entry["item_id"])) and item["item_type"] == "vendor"
        }
        self.backup_foods = {
            item["food_id"] for entry in entries if entry["priority"] == "backup"
            if (item := self.facts.get("catalog", entry["item_id"])) and item["item_type"] == "food"
        }

    def gap(self, field, reason, *, entry=None, kind="facts", object_type="trip", object_id=None, blocking=None, **detail):
        required = (entry is None or entry["priority"] == "must") if blocking is None else blocking
        gap = {"field": field, "reason": reason, "kind": kind, "object_type": object_type,
               "object_id": object_id or (entry["item_id"] if entry else self.snapshot_id),
               "date": self.day.isoformat(), "requirement": "blocking" if required else "advisory", **detail}
        if entry:
            gap["item_id"] = entry["item_id"]
        key = tuple(gap.get(name) for name in ("field", "reason", "object_type", "object_id", "item_id", "meal"))
        if key in self.gap_keys:
            existing = self.gap_keys[key]
            if required:
                existing["requirement"] = "blocking"
            return existing
        self.gap_keys[key] = gap
        self.gaps.append(gap)
        if entry:
            status = "user_info_missing" if kind == "user_info" else "facts_missing"
            if field == "diet_unverified":
                status = "diet_unverified"
            self.outcomes[entry["item_id"]] = {"status": status, "reason": field}
        return gap

    def location(self, place_id, label=None):
        row = self.facts.get("place", place_id)
        loc = Location(loc_id=f"place:{place_id}", place_id=place_id, label=label or (row["name"] if row else place_id),
                       lon=row.get("longitude") if row else None, lat=row.get("latitude") if row else None,
                       coordinate_system=row.get("coordinate_system", "unknown") if row else "unknown")
        self.locations[loc.loc_id] = loc
        return loc.loc_id

    def opening_rules(self, place_id):
        result = []
        for rule in self.facts.opening(place_id, self.day):
            window = opening_window(self.facts, rule, self.day)
            if window is not None:
                result.append((rule, *window))
        return result

    def opening_gap_reason(self, place_id, missing):
        return "place_closed" if any(rule["closed"] for rule in self.facts.opening(place_id, self.day)) else missing

    def duration(self, entry):
        return user_estimate(value(self.document, "visit_durations", {}).get(entry["item_id"]))

    def add(self, activity, **detail):
        activity.date = self.day
        self.activities.append(activity)
        self.details[activity.activity_id] = detail

    def entry_authorized(self, place_id, item_id):
        return any(authorization["place_id"] == place_id and authorization["date"] == self.day.isoformat()
                   and authorization["for_item_id"] == item_id
                   for authorization in value(self.document, "entry_authorizations", []))

    def place(self, entry, item):
        place = self.facts.get("place", item["place_id"])
        rules = self.opening_rules(item["place_id"])
        if not rules:
            self.gap("opening_rules", self.opening_gap_reason(item["place_id"], "dated_rule_missing"),
                     entry=entry, object_type="place", object_id=item["place_id"])
        if not usable(place):
            self.gap("location", "place_unavailable", entry=entry)
        if not rules or not usable(place):
            return
        explicit = self.duration(entry)
        duration = explicit or place_estimate(place, self.model_estimates)
        kind = "park_visit" if place["place_type"] in PARK_TYPES else "visit"
        project_park = kind == "park_visit" and (
            place["place_id"] in self.projects.values()
            or any(usable(row) for row in self.facts.find("place", parent_place_id=place["place_id"]))
            or any(usable(row) for row in self.facts.find("program", place_id=place["place_id"])))
        if project_park and not explicit:
            duration = empty_park_estimate(duration)
        for rule, opens, closes, last in rules:
            identity = f"visit:{entry['item_id']}:{rule['rule_id']}"
            if rule["basis"] != "dated":
                identity += f":{self.day.isoformat()}"
            activity = Activity(
                activity_id=identity, kind=kind, item_id=entry["item_id"], satisfies_items=[entry["item_id"]],
                loc_id=self.location(place["place_id"]), earliest_start=opens, latest_end=closes, last_entry=last,
                duration_min=duration["minutes"], origin="basket",
                park_duration_fixed=bool(explicit and project_park),
                evidence=self.facts.reference("place", place["place_id"]) + self.facts.opening_references(rule),
            )
            self.add(activity, title=item["title"], place_id=place["place_id"], **opening_identity(rule),
                     visit_duration=duration, project_park=project_park)
            if kind == "park_visit":
                self.parks.setdefault(place["place_id"], []).append(activity)

    def nest_place_projects(self):
        for activity in list(self.activities):
            park_id = self.projects.get(activity.item_id)
            if not park_id or not self.park_requested(park_id):
                continue
            detail = self.details.pop(activity.activity_id)
            self.activities.remove(activity)
            place_id = detail["place_id"]
            if activity.kind == "park_visit":
                self.parks[place_id].remove(activity)
            parents = self.parks.get(park_id, [])
            if not parents:
                self.gap("opening_rules", "parent_visit_unavailable", entry=self.entries_by_item[activity.item_id])
            for parent in parents:
                self.add(activity.model_copy(update={"activity_id": f"{activity.activity_id}:in:{parent.activity_id}",
                                                     "kind": "visit", "parent_activity_id": parent.activity_id,
                                                     "park_duration_fixed": False}),
                         **{**detail, "project_park": False, "parent_place_id": park_id})

    def set_park_project_durations(self):
        parents = {activity.parent_activity_id for activity in self.activities if activity.parent_activity_id}
        for activity in self.activities:
            detail = self.details[activity.activity_id]
            if activity.activity_id in parents and detail.get("project_park") and detail["visit_duration"]["basis"] != "user":
                activity.park_base_min = POLICY.park_base_min
                activity.park_empty_min = detail["visit_duration"]["minutes"]
                activity.duration_min = min(POLICY.park_base_min, detail["visit_duration"]["minutes"])

    def park_requested(self, park_id):
        return any(entry["priority"] in ("must", "want")
                   and (item := self.facts.get("catalog", entry["item_id"]))
                   and item["item_type"] == "place" and item["place_id"] == park_id for entry in self.entries)

    def entry_parks(self, entry, park, session, duration):
        if not self.entry_authorized(park["place_id"], entry["item_id"]):
            self.gap("entry_authorizations", "necessary_entry_not_authorized", entry=entry, kind="user_info",
                     place_id=park["place_id"], for_item_id=entry["item_id"])
            return []
        rules = self.opening_rules(park["place_id"])
        if not rules:
            self.gap("opening_rules", self.opening_gap_reason(park["place_id"], "dated_rule_missing"),
                     entry=entry, object_type="place", object_id=park["place_id"])
        result = []
        for rule, opens, closes, last in rules:
            activity = Activity(
                activity_id=f"entry:{entry['item_id']}:{session['session_id']}:{rule['rule_id']}", kind="park_visit",
                item_id=None, satisfies_items=[], loc_id=self.location(park["place_id"]), earliest_start=opens,
                latest_end=closes, last_entry=last, duration_min=duration + POLICY.entry_overhead_min,
                origin="system", entry_only=True,
                evidence=self.facts.reference("place", park["place_id"]) + self.facts.opening_references(rule),
            )
            self.add(activity, title=park["name"], place_id=park["place_id"], **opening_identity(rule),
                     for_item_id=entry["item_id"], entry_only=True)
            result.append(activity)
        return result

    def program(self, entry, item):
        program = self.facts.get("program", item["program_id"])
        if not usable(program):
            self.gap("sessions", "program_unavailable", entry=entry)
            return
        sessions = [row for row in self.facts.find("session", program_id=item["program_id"])
                    if row["business_date"] == self.day.isoformat() and usable(row)]
        if not sessions:
            dates = sorted({row["business_date"] for row in self.facts.find("session", program_id=item["program_id"])})
            self.gap("sessions", "no_sessions_on_date", entry=entry, nearest_known_dates=dates)
            return
        preference = session_preference(self.document, entry["item_id"], self.day)
        strength = self.document.get("session_preferences", {}).get("strength")
        if preference and strength == "hard":
            timed = [row for row in sessions if dated_minute(row["starts_at"], self.day) is not None]
            sessions = [row for row in timed if in_session_window(preference, dated_minute(row["starts_at"], self.day))]
            if timed and not sessions:
                self.gap("sessions", "no_sessions_in_window", entry=entry, window=preference["window"])
                return
        park = ancestor_park(self.facts, program["place_id"])
        park_entries = [candidate for candidate in self.entries if candidate["priority"] in ("must", "want")
                        if (catalog := self.facts.get("catalog", candidate["item_id"])) and park
                        and catalog["item_type"] == "place" and catalog["place_id"] == park["place_id"]]
        available = 0
        for session in sessions:
            duration = self.show_durations.for_session(program, session, self.day)
            window = session_window(self.facts, session, self.day, estimated_minutes=duration["minutes"]) if duration else None
            if window is None:
                self.gap("session_time", "session_time_invalid",
                         entry=entry, object_type="session", object_id=session["session_id"], blocking=False)
                continue
            start, end = window
            available += 1
            parents = []
            if park:
                if park_entries:
                    parents = self.parks.get(park["place_id"], [])
                    if not parents:
                        # A required program cannot bypass missing parameters of its requested full park visit.
                        inherited = [gap for gap in self.gaps if gap.get("item_id") in {p["item_id"] for p in park_entries}]
                        for gap in inherited:
                            self.gap(gap["field"], "parent_visit_unavailable", entry=entry, kind=gap["kind"], suggestion=None)
                        if not inherited:
                            self.gap("opening_rules", "parent_visit_unavailable", entry=entry)
                        continue
                else:
                    parents = self.entry_parks(entry, park, session, end - start)
                    if not parents:
                        continue
            else:
                if not session["stage_place_id"] or not usable(self.facts.get("place", session["stage_place_id"])):
                    self.gap("location", "session_location_missing", entry=entry)
                    continue
            for parent in parents or [None]:
                identity = f"session:{session['session_id']}:{parent.activity_id if parent else 'standalone'}"
                self.add(Activity(
                    activity_id=identity, kind="session", item_id=entry["item_id"], satisfies_items=[entry["item_id"]],
                    loc_id=self.location(session["stage_place_id"] or park["place_id"]),
                    parent_activity_id=parent.activity_id if parent else None, fixed_start=start, fixed_end=end,
                    admission_deadline=dated_minute(session.get("admission_deadline"), self.day),
                    earliest_start=start, latest_end=end, duration_min=end - start, origin="basket",
                    policy_penalties=["session_window_hit" if in_session_window(preference, start) else "session_window_miss"]
                    if preference and strength == "soft" else [],
                    evidence=self.facts.reference("program", program["program_id"]) + self.facts.reference("session", session["session_id"]),
                ), title=item["title"], place_id=session["stage_place_id"] or park["place_id"], session_id=session["session_id"],
                    program_id=program["program_id"], parent_place_id=park["place_id"] if park else None,
                    visit_duration=duration)
        if available == 0:
            self.gap("session_time", "no_usable_session_time", entry=entry)

    def vendor_options(self, entry, vendor_ids, *, food_id=None):
        valid, diet_rejected, unauthorized = [], [], []
        for vendor_id, supply in vendor_ids:
            vendor = self.facts.get("vendor", vendor_id)
            if not usable(vendor):
                continue
            rejected = diet_issues(self.document, vendor)
            if rejected:
                diet_rejected.extend(rejected)
                continue
            if vendor_id in self.backup_vendors and entry["item_id"] != f"vendor:{vendor_id}":
                if not self.entry_authorized(vendor["place_id"], entry["item_id"]):
                    unauthorized.append(vendor)
                    continue
            if not vendor["place_id"]:
                continue
            rules = self.opening_rules(vendor["place_id"])
            if not rules:
                self.gap("opening_rules", self.opening_gap_reason(vendor["place_id"], "vendor_dated_rule_missing"),
                         entry=entry, object_type="vendor", object_id=vendor_id, blocking=False)
            for rule, opens, closes, last in rules:
                valid.append((vendor, supply, rule, opens, closes, last))
        if not valid:
            if unauthorized:
                for vendor in unauthorized:
                    self.gap("entry_authorizations", "backup_vendor_requires_choice", kind="user_info", entry=entry,
                             place_id=vendor["place_id"], vendor_id=vendor["vendor_id"], for_item_id=entry["item_id"])
            else:
                self.gap("diet_unverified" if diet_rejected else "opening_rules",
                         "no_verified_diet_option" if diet_rejected else "no_usable_vendor", entry=entry,
                         rejected_conditions=sorted(set(diet_rejected)))
        catalog = self.facts.get("catalog", entry["item_id"])
        for vendor, supply, rule, opens, closes, last in valid:
            self.add_vendor_visit(entry, catalog, vendor, supply, rule, opens, closes, last, food_id)

    def add_vendor_visit(self, entry, catalog, vendor, supply, rule, opens, closes, last, food_id):
        place = self.facts.get("place", vendor["place_id"])
        override = self.duration(entry)
        duration = override or data_estimate(place or {})
        options = [(None, opens, closes, duration or vendor_estimate(vendor, place))]
        if override is None:
            for meal in self.effective_meals:
                if not matches_meal(vendor, entry["item_id"], food_id, meal):
                    continue
                start = max(opens, meal["start"])
                end = min(closes, meal["end"])
                if duration is None and start + meal["stay_min"] <= end and (last is None or start <= last):
                    options.append((meal["meal"], start, end, meal_estimate(meal)))
        identity = f"eat:{entry['item_id']}:{vendor['vendor_id']}:{rule['rule_id']}"
        if rule["basis"] != "dated":
            identity += f":{self.day.isoformat()}"
        for meal_name, start, end, estimate in options:
            evidence = self.facts.reference("vendor", vendor["vendor_id"]) + self.facts.opening_references(rule)
            if supply:
                evidence += self.facts.reference("supply", supply["supply_id"]) + self.facts.reference("food", food_id)
            activity = Activity(
                activity_id=f"{identity}:{meal_name}" if meal_name else identity,
                kind="food" if food_id else "visit", item_id=entry["item_id"], satisfies_items=[entry["item_id"]],
                loc_id=self.location(vendor["place_id"]), earliest_start=start, latest_end=end, last_entry=last,
                duration_min=estimate["minutes"], origin="basket", evidence=evidence,
                dining={"vendor_id": vendor["vendor_id"], "dish_id": dish_identity(food_id, catalog["title"] if food_id else None)},
            )
            self.add(activity, title=catalog["title"], place_id=vendor["place_id"], vendor_id=vendor["vendor_id"],
                     **opening_identity(rule), supply_id=supply["supply_id"] if supply else None,
                     food_id=food_id, visit_duration=estimate, estimated_meal=meal_name,
                     selected_vendor={"vendor_id": vendor["vendor_id"], "place_id": vendor["place_id"],
                                                    "title": self.locations[activity.loc_id].label})

    def eat(self, entry, item):
        if item["item_type"] == "vendor":
            self.vendor_options(entry, [(item["vendor_id"], None)])
            return
        supplies = [row for row in self.facts.find("supply", food_id=item["food_id"]) if available_supply(self.facts, row, self.day)]
        if not supplies:
            self.gap("supply", "supply_missing", entry=entry)
            return
        self.vendor_options(entry, [(supply["vendor_id"], supply) for supply in supplies], food_id=item["food_id"])

    def meal_anchors(self):
        anchors = []
        for entry in self.entries:
            if entry["priority"] == "backup":
                continue
            item = self.facts.get("catalog", entry["item_id"])
            if item and item["item_type"] in ("place", "vendor"):
                row = item if item["item_type"] == "place" else self.facts.get("vendor", item["vendor_id"])
                place = self.facts.get("place", row["place_id"]) if row else None
                if place:
                    point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"])
                    if point:
                        anchors.append(point)
        for name in ("start_point", "end_point"):
            endpoint = value(self.document, name, {})
            place = self.facts.get("place", endpoint.get("place_id"))
            point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"]) if place else gcj02_point(
                endpoint.get("lon"), endpoint.get("lat"), endpoint.get("coordinate_system"))
            if point:
                anchors.append(point)
        return anchors

    def unavailable_ranking(self, meal, list_name, rank, dish, vendor_id=None):
        self.assumptions.append({"code": "meal_ranking_entry_unavailable", "meal": meal["meal"], "list": list_name,
                                 "rank": rank, "dish": dish.name, "food_id": dish.food_id, "vendor_id": vendor_id})

    def ranked_supplies(self, dish):
        if dish.vendors:
            return [(vendor_id, None) for vendor_id in dish.vendors]
        return [(row["vendor_id"], row) for row in self.facts.find("supply", food_id=dish.food_id)
                if available_supply(self.facts, row, self.day)]

    def ranked_vendor(self, vendor_id, meal):
        vendor = self.facts.get("vendor", vendor_id)
        place = self.facts.get("place", vendor.get("place_id")) if usable(vendor) else None
        if not (usable(place) and vendor_id not in self.backup_vendors
                and serves_meal(vendor["meal_periods"], meal["meal"]) and not diet_issues(self.document, vendor)):
            return None
        rules = [row for row in self.opening_rules(place["place_id"])
                 if max(row[1], meal["start"]) + meal["stay_min"] <= min(row[2], meal["end"])
                 and (row[3] is None or max(row[1], meal["start"]) <= row[3])]
        return (place, rules) if rules else None

    def meal_candidates(self, meal):
        anchors = self.meal_anchors()
        candidates = {}
        spicy = likes_spicy(value(self.document, "taste_preferences", []))
        no_spice = self.document.get("spiciness", {}).get("strength") == "hard" and value(self.document, "spiciness", {}).get("max") == "none"
        for rank, (list_name, dish) in enumerate(ranked_dishes(meal["meal"], spicy), 1):
            if dish.food_id and not usable(self.facts.get("food", dish.food_id)):
                self.unavailable_ranking(meal, list_name, rank, dish)
                continue
            if dish.food_id in self.backup_foods or (list_name == SPICY and no_spice):
                continue
            dish_id = dish_identity(dish.food_id, dish.name)
            for vendor_id, supply in self.ranked_supplies(dish):
                if not usable(self.facts.get("vendor", vendor_id)):
                    self.unavailable_ranking(meal, list_name, rank, dish, vendor_id)
                    continue
                key = (vendor_id, dish_id)
                if key in candidates:
                    continue
                option = self.ranked_vendor(vendor_id, meal)
                if not option:
                    continue
                place, rules = option
                point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"])
                distance = min((distance_m(point, anchor) for anchor in anchors), default=0) if point else float("inf")
                candidates[key] = (rank, distance, vendor_id, place, rules, list_name, dish, supply)
        closest_by_dish, best_by_vendor = {}, {}
        for key, candidate in candidates.items():
            vendor_id, dish_id = key
            distance = candidate[1]
            best_by_vendor.setdefault(vendor_id, key)
            closest = closest_by_dish.get(dish_id)
            if closest is None or (distance, vendor_id) < (candidates[closest][1], closest[0]):
                closest_by_dish[dish_id] = key
        ranked = list(closest_by_dish.values())[:POLICY.meal_ranked_limit]
        nearby = sorted(best_by_vendor.values(), key=lambda key: (candidates[key][1], candidates[key][0], key[0]))
        kept = dict.fromkeys([*ranked, *nearby[:POLICY.meal_nearby_limit]])
        self.assumptions.append({"code": "meal_candidates_pruned", "meal": meal["meal"], "kept": len(kept),
                                 "available": len(candidates), "ranked_limit": POLICY.meal_ranked_limit,
                                 "nearby_limit": POLICY.meal_nearby_limit,
                                 "detail": "取榜单前五道菜各最近的一家可用门店，及距本日景区、门店或起终点最近的三家榜单门店，合并去重。"})
        return [candidates[key] for key in kept]

    def in_park_meals(self, need):
        if diet_issues(self.document, {}):
            return
        for place_id, parks in self.parks.items():
            facilities = sorted(
                (row for row in self.facts.find("facility", place_id=place_id) if usable(row)
                 and (row.get("category") == "food" or (row.get("description") or "").startswith("food；"))),
                key=lambda row: row["facility_id"],
            )
            if not facilities:
                continue
            names = "、".join(row["name"] for row in facilities)
            evidence = [ref for row in facilities for ref in self.facts.reference("facility", row["facility_id"])]
            for park in parks:
                if park.entry_only:
                    continue
                start = max(need.window_start, park.earliest_start)
                end = min(need.window_end, park.latest_end)
                if end - start < need.stay_min:
                    continue
                self.add(Activity(
                    activity_id=f"system:{need.need_id}:in_park:{park.activity_id}", kind="meal", item_id=None,
                    satisfies_items=[], satisfies_meals=[need.need_id], loc_id=park.loc_id,
                    parent_activity_id=park.activity_id, earliest_start=start, latest_end=end,
                    duration_min=need.stay_min, origin="system", evidence=evidence,
                    cost={"reason": "in_park_dining_price_missing"},
                    meal_note=f"园内就餐：{names}（园内餐饮营业时间未收录，以现场为准）",
                ), title=MEAL_LABELS[need.meal], place_id=place_id)

    def meals(self):
        effective = {meal["meal"]: meal for meal in self.effective_meals}
        for authorized in authorized_meals(self.document, self.day):
            meal = effective.get(authorized["meal"], authorized)
            need_id = f"meal:{self.day.isoformat()}:{meal['meal']}"
            need = MealNeed(need_id=need_id, date=self.day, meal=meal["meal"], stay_min=meal["stay_min"],
                            window_start=meal["start"], window_end=meal["end"])
            self.meal_needs.append(need)
            if meal["meal"] not in effective:
                continue
            for activity in self.activities:
                detail = self.details[activity.activity_id]
                vendor = self.facts.get("vendor", detail.get("vendor_id"))
                start = max(activity.earliest_start, need.window_start)
                if (vendor and activity.origin == "basket" and activity.duration_min >= need.stay_min
                        and ((detail.get("visit_duration") or {}).get("basis") != "meal_default"
                             or detail.get("estimated_meal") == meal["meal"])
                        and start + activity.duration_min <= min(activity.latest_end, need.window_end)
                        and (activity.last_entry is None or start <= activity.last_entry)
                        and matches_meal(vendor, activity.item_id, detail.get("food_id"), meal)):
                    activity.satisfies_meals.append(need_id)
            for rank, _, vendor_id, place, rules, list_name, dish, supply in self.meal_candidates(authorized):
                dish_id = dish_identity(dish.food_id, dish.name)
                for rule, opens, closes, last in rules:
                    evidence = self.facts.reference("vendor", vendor_id) + self.facts.opening_references(rule)
                    if dish.food_id:
                        evidence += self.facts.reference("food", dish.food_id)
                    if supply:
                        evidence += self.facts.reference("supply", supply["supply_id"])
                    self.add(Activity(
                        activity_id=f"system:{need_id}:{vendor_id}:{rule['rule_id']}:{dish_id}", kind="meal", item_id=None,
                        satisfies_items=[], satisfies_meals=[need_id], loc_id=self.location(place["place_id"]),
                        earliest_start=opens, latest_end=closes, last_entry=last, duration_min=need.stay_min, origin="system",
                        evidence=evidence, dining={"vendor_id": vendor_id, "dish_id": dish_id},
                        meal_pick={"list": list_name, "rank": rank, "dish": dish.name},
                    ), title=place["name"], place_id=place["place_id"], vendor_id=vendor_id, food_id=dish.food_id,
                        supply_id=supply["supply_id"] if supply else None, **opening_identity(rule),
                        selected_vendor={"vendor_id": vendor_id, "place_id": place["place_id"], "title": place["name"]})
            self.in_park_meals(need)
            if not any(need_id in a.satisfies_meals for a in self.activities):
                self.gap("meal_vendor", "no_usable_meal_vendor", blocking=False, meal=meal["meal"])

    def endpoint(self, name):
        point = value(self.document, name, {})
        if not point.get("place_id") and (point.get("lat") is None or point.get("lon") is None):
            self.gap(name, "location_unresolved", kind="user_info")
            return None
        if point.get("place_id"):
            return self.locations[self.location(point["place_id"], point["label"])]
        identity = f"coordinates:{point['coordinate_system']}:{point['lat']}:{point['lon']}"
        loc = Location(loc_id=identity, place_id=None, label=point["label"], lon=point["lon"], lat=point["lat"],
                       coordinate_system=point["coordinate_system"])
        self.locations[identity] = loc
        return loc

    def transfer_estimates(self, start, end):
        route_locations = {a.loc_id for a in self.activities if a.parent_activity_id is None}
        core_locations = {a.loc_id for a in self.activities if a.parent_activity_id is None and a.kind != "meal"}
        core_locations.update(endpoint.loc_id for endpoint in (start, end) if endpoint)
        origins = route_locations | ({start.loc_id} if start else set())
        destinations = route_locations | ({end.loc_id} if end else set())
        modes = value(self.document, "transport_modes", [])
        for origin in sorted(origins):
            for destination in sorted(destinations):
                if origin == destination:
                    continue
                if end and origin == end.loc_id and (not start or end.loc_id != start.loc_id):
                    continue
                if start and destination == start.loc_id and (not end or start.loc_id != end.loc_id):
                    continue
                estimate = self.provider.estimate(self.locations[origin], self.locations[destination], modes, self.day)
                if isinstance(estimate, Gap):
                    self.gap("transfer", estimate.reason, object_type="location_pair", object_id=f"{origin}->{destination}",
                             from_loc=origin, to_loc=destination, source_ref=estimate.source_ref,
                             blocking=origin in core_locations and destination in core_locations)
                else:
                    self.transfers.append(Transfer(date=self.day, from_loc=origin, to_loc=destination, minutes=estimate.minutes,
                                                   mode=estimate.mode, source_ref=estimate.source_ref,
                                                   walking_m=walking_distance(estimate.mode, estimate.source_ref)))

    def build(self):
        assigned = value(self.document, "day_assignments", {})
        for entry in sorted(self.entries, key=lambda entry: entry["item_id"] in self.projects):
            item = self.facts.get("catalog", entry["item_id"])
            item_type = item["item_type"] if item else entry["item_id"].split(":")[0]
            self.interests.append(Interest(item_id=entry["item_id"], item_type=item_type, group=entry["interest_group"],
                                           priority=entry["priority"], rank=entry.get("rank")))
            if entry["item_id"] in assigned and assigned[entry["item_id"]] != str(self.day):
                continue
            if entry["priority"] == "backup":
                self.outcomes[entry["item_id"]] = {"status": "backup_not_used", "reason": "backup_not_used"}
            elif item is None or item["publish_status"] != "published":
                self.gap("catalog", "item_unavailable", entry=entry)
            elif item_type == "place":
                self.place(entry, item)
        self.nest_place_projects()
        for entry in self.entries:
            if entry["item_id"] in assigned and assigned[entry["item_id"]] != str(self.day):
                continue
            if entry["priority"] == "backup":
                continue
            item = self.facts.get("catalog", entry["item_id"])
            if item is None or item["publish_status"] != "published":
                continue
            if item["item_type"] == "program":
                self.program(entry, item)
            elif item["item_type"] in ("food", "vendor"):
                self.eat(entry, item)
        self.set_park_project_durations()
        self.meals()
        usable_items = {item for activity in self.activities for item in activity.satisfies_items}
        for item in usable_items:
            self.outcomes.pop(item, None)
        for gap in self.gaps:
            if gap.get("item_id") in usable_items:
                gap["requirement"] = "advisory"
        rest = value(self.document, "rest", {})
        if rest.get("needed") and not rest["windows"]:
            self.gap("rest", "rest_window_missing", kind="user_info")
        if rest.get("needed"):
            dates = value(self.document, "dates")
            prefix = f"rest:{self.day}" if dates["start_date"] != dates["end_date"] else "rest"
            self.rests = [Rest(rest_id=f"{prefix}:{index}", date=self.day, window_start=clock_minute(window["start"]),
                               window_end=clock_minute(window["end"]), duration_min=window["duration_min"])
                          for index, window in enumerate(rest["windows"])]
            self.assumptions.append({"code": "rest_time_only", "detail": "休息只预留时间，不代表有座椅等设施。"})
        start, end = self.endpoint("start_point"), self.endpoint("end_point")
        self.transfer_estimates(start, end)
        parents = {activity.parent_activity_id for activity in self.activities if activity.parent_activity_id}
        if parents:
            self.assumptions.append({"code": "in_park_transition_estimate", "minutes": POLICY.in_park_transition_min,
                                     "detail": "园内项目间隔为估计缓冲，无路网依据"})
        if any(activity.activity_id in parents and not (activity.park_base_min or activity.park_duration_fixed)
               for activity in self.activities):
            self.assumptions.append({"code": "entry_overhead_estimate", "minutes": POLICY.entry_overhead_min,
                                     "detail": "进出园时间采用策略缓冲，不是现场实测。"})
        for field in ("spiciness", "dietary_exclusions"):
            if value(self.document, field) and self.document[field].get("strength") == "soft":
                self.assumptions.append({"code": "soft_diet_note", "field": field, "detail": "饮食软偏好未作为硬筛选条件。"})
        blocking = [gap for gap in self.gaps if gap["requirement"] == "blocking"]
        status = "need_user_info" if any(gap["kind"] == "user_info" for gap in blocking) else "need_facts" if blocking else None
        window = daily_window(self.document, self.day)
        trip_day = Day(date=self.day, window_start=clock_minute(window["start"]), window_end=clock_minute(window["end"]),
                       start=start, end=end) if start and end else None
        problem = None
        if status is None:
            problem = PlannerInput(
                input_snapshot_id=self.snapshot_id, policy_version=POLICY.policy_version,
                budget={"max_seconds": POLICY.max_seconds, "workers": POLICY.workers},
                day=trip_day, interests=self.interests, activities=self.activities, transfers=self.transfers,
                meal_needs=self.meal_needs, rests=self.rests, participating_groups=self.groups,
                pace=value(self.document, "pace", "balanced"), play_eat_focus=value(self.document, "play_eat_focus", "balanced"),
            )
        return {
            "snapshot_version": "s9-1", "date": self.day.isoformat(), "entries": self.entries,
            "trip_day": trip_day.model_dump(mode="json") if trip_day else None,
            "meal_needs": [row.model_dump(mode="json") for row in self.meal_needs],
            "rests": [row.model_dump(mode="json") for row in self.rests],
            "document": self.document, "participating_groups": self.groups, "facts": self.facts.used,
            "activities": [a.model_dump(mode="json") for a in self.activities], "activity_details": self.details,
            "locations": {identity: loc.model_dump() for identity, loc in self.locations.items()},
            "transfers": [t.model_dump(mode="json") for t in self.transfers], "gaps": self.gaps,
            "needs": [gap for gap in self.gaps if gap["kind"] == "user_info"], "outcomes": self.outcomes,
            "assumptions": self.assumptions, "business_result": status,
            "planner_input": problem.model_dump(mode="json") if problem else None,
        }


def prepare(snapshot_id: str, entries: list, document: dict, groups: list, day: date, facts: dict,
            provider: TransferProvider, *, lodging=None, expense_context=None, weather=None, replan=None,
            coverage_exceptions=(), interest_snapshot_id=None, lodging_failures=None, provisional=False,
            model_estimates=None, show_estimates=None) -> dict:
    from .multiday import prepare_trip

    snapshot = prepare_trip(snapshot_id, entries, document, groups, day, facts, provider,
                            lodging=lodging or {}, expense_context=expense_context, weather=weather, replan=replan,
                            lodging_failures=lodging_failures, provisional=provisional, model_estimates=model_estimates,
                            show_estimates=show_estimates)
    snapshot["coverage_exceptions"] = list(coverage_exceptions)
    snapshot["interest_snapshot_id"] = interest_snapshot_id
    if snapshot["planner_input"]:
        add_scoring_inputs(snapshot, coverage_exceptions, interest_snapshot_id)
    return snapshot


def add_scoring_inputs(snapshot, coverage_exceptions, interest_snapshot_id):
    from bianliang.planner.contract import default_rests
    from bianliang.planning.costs import planner_costs

    document = snapshot["document"]
    problem = snapshot["planner_input"]
    days = [Day.model_validate(row) for row in snapshot["days"]]
    dates = {str(day.date) for day in days}
    context = snapshot.get("replan")
    scope = context["scope"] if context else {}
    walking = value(document, "walking_limit")
    walking_hard = bool(walking and document["walking_limit"].get("strength") == "hard")
    reduce_walking = dates if walking and not walking_hard else set()
    if scope.get("walking") == "reduce":
        reduce_walking |= set(scope.get("walking_dates", scope["dates"])) & dates
    default_rest = document.get("rest", {}).get("state", "unset") == "unset"
    if default_rest and problem["pace"] == "relaxed":
        from bianliang.planning.replan import preserved

        history = [row for row in preserved(context) if row["kind"] == "rest"] if context else []
        for day in days:
            dated_history = [row for row in history if row["date"] == str(day.date)]
            counted = sum(row["end"] - row["start"] for row in dated_history if row["end"] - row["start"] >= 30
                          and context["states"].get(row["activity_id"], {}).get("state") != "skipped")
            remaining = 60 - counted - sum(row["duration_min"] for row in snapshot["rests"] if row["date"] == str(day.date)
                                           and row["duration_min"] >= 30)
            reserved = {row["activity_id"] for row in dated_history}
            snapshot["rests"].extend(rest.model_dump(mode="json") for rest in default_rests(day, remaining, reserved))
        snapshot["assumptions"].append({"code": "default_rest", "detail": "轻松节奏每天预留共 60 分钟休息，优先安排在 12:00–17:00。"})
    costs = planner_costs(snapshot)
    problem.update(coverage_exceptions=list(coverage_exceptions), interest_snapshot_id=interest_snapshot_id,
                   is_replan=bool(context), covered_items=snapshot.get("covered_items", []),
                   free_days=sorted(dates.intersection(value(document, "free_days", []))),
                   rests=snapshot["rests"], default_rest=False, transfers=snapshot["transfers"],
                   reduce_walking_dates=sorted(reduce_walking), walking_hard=walking_hard,
                   walking_limit_m=int(walking["max_km"] * 1000) if walking else None, cost_rules=costs)
    validated = PlannerInput.model_validate(problem)
    for day in days:
        if not validated.walking_unknown(day.date):
            continue
        if walking_hard or str(day.date) in reduce_walking:
            detail = ("部分候选路段缺步行数据，含这些路段的路线无法完整核对步行上限。" if walking_hard else
                      "缺步行数据，未按少走路优化。")
            snapshot["assumptions"].append({"code": "walking_data_missing", "date": str(day.date), "detail": detail})
            snapshot["gaps"].append({"field": "walking_limit", "reason": "walking_data_missing", "kind": "facts",
                                     "object_type": "trip", "object_id": snapshot["input_snapshot_id"],
                                     "date": str(day.date), "requirement": "advisory", "item_id": None})


def walking_distance(mode, source):
    explicit = source.get("walking_m")
    if type(explicit) is int and explicit >= 0:
        return explicit
    if mode in ("taxi", "drive", "bike"):
        return 0
    if mode != "walk":
        return None
    meters = source.get("distance_m")
    if meters is None:
        meters = (source.get("modes") or {}).get(mode, {}).get("distance_m")
    return meters if type(meters) is int and meters >= 0 else None
