from copy import deepcopy
from datetime import date
from itertools import combinations

from bianliang.content.diet import DishDiet
from bianliang.content.opening import opening_identity
from bianliang.content.show_schedule import CONFLICT, CONFLICT_NOTE, SHOW_KIND, regular_selection, sessions_on
from bianliang.planner.contract import Activity, Day, Interest, Location, PlannerInput, Rest, Transfer
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import available_supply, confirmed_closed, dated_minute, opening_window, session_window
from bianliang.planning.facts import Facts, reference_eligible, usable
from bianliang.planning.identity import eat_id, entry_id, nested_visit_id, rest_id, session_id, visit_id
from bianliang.planning.meal_candidates import add_meal_candidates, basket_visit_fits_meal, day_anchors
from bianliang.planning.meal_rankings import dish_identity
from bianliang.planning.meals import clock_minute, effective_meals
from bianliang.planning.park_durations import PARK_TYPES, ancestor_park, empty_park_estimate, project_parks
from bianliang.planning.show_durations import ShowDurations
from bianliang.planning.transfers import Gap, TransferProvider, is_open_endpoint, peak_extra_minutes, transfer_modes, transfer_pairs
from bianliang.planning.visit_durations import data_estimate, matches_meal, meal_estimate, place_estimate, user_estimate, vendor_estimate
from bianliang.providers.coordinates import distance_m, gcj02_point
from bianliang.requirements.defaults import daily_window, effective_value
from bianliang.requirements.fields import OPEN_ENDPOINT_LABELS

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
    return issues


PARTIAL_DISH_LIMIT = 4


def partial_dish_sets(pairs, dish_pairs, stays):
    """Generate proper subsets. Large menus use a linear number of variants."""
    dishes = list(pairs)
    if len(dishes) <= PARTIAL_DISH_LIMIT:
        subsets = (subset for count in range(1, len(dishes)) for subset in combinations(dishes, count))
    else:
        shared = [dish for dish in dishes if sum(dish in other for other in dish_pairs.values()) > 1]
        own = [dish for dish in dishes if dish not in shared]
        # Keep individual dishes, shared-dish splits, and groups that fit shorter stays.
        durations = {dish: (user_estimate(stays.get(dish)) or {}).get("minutes", 0) for dish in dishes}
        subsets = [[dish] for dish in dishes] + [own] + [[*own, dish] for dish in shared]
        subsets += [[dish for dish in dishes if dish != omitted] for omitted in shared]
        subsets += [[dish for dish in dishes if durations[dish] <= limit] for limit in sorted(set(durations.values()))]
    indices = {dish: index for index, dish in enumerate(dishes)}
    unique = dict.fromkeys(tuple(sorted(indices[dish] for dish in subset))
                           for subset in subsets if 0 < len(subset) < len(dishes))
    return [("part-" + "-".join(map(str, subset)), [dishes[index] for index in subset]) for subset in unique]


class Preparation:
    def __init__(self, snapshot_id, entries, document, groups, day, rows, provider, model_estimates=None, show_estimates=None,
                 planned_vendors=None, *, prune_vendors: bool = True, booked_elsewhere=(), skipped_vendors=frozenset()):
        self.snapshot_id, self.entries, self.document = snapshot_id, entries, deepcopy(document)
        self.groups, self.day, self.facts, self.provider = groups, day, Facts(rows), provider
        self.diet = DishDiet(document)
        self.diet_rejected_basket_meals = set()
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
        self.dish_pairs = {}
        # 途中修改时原行程里这道菜所在的店（菜品 → 店，含已约好的），筛店时一定保留。
        self.planned_vendors = planned_vendors or {}
        self.prune_vendors = prune_vendors
        self.booked_elsewhere = booked_elsewhere
        # 途中重排沿用的备选店：系统补饭不挑这几家（总纲第 6 节 VA1）。
        self.skipped_vendors = skipped_vendors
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
        rules = self.facts.opening(place_id, self.day)
        return "place_closed" if (rules and any(rule.get("segment", 1) == 1 for rule in rules)
                                  and all(confirmed_closed(self.facts, rule, self.day) for rule in rules)) else missing

    def duration(self, entry, extra_items=()):
        saved = value(self.document, "visit_durations", {})
        estimates = [estimate for item_id in [entry["item_id"], *extra_items] if (estimate := user_estimate(saved.get(item_id)))]
        return max(estimates, key=lambda estimate: estimate["minutes"], default=None)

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
            activity = Activity(
                activity_id=visit_id(entry["item_id"], rule, self.day), kind=kind,
                item_id=entry["item_id"], satisfies_items=[entry["item_id"]],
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
                self.add(activity.model_copy(update={"activity_id": nested_visit_id(activity.activity_id, parent.activity_id),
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
        catalog_items = [
            row["item_id"] for row in self.facts.find("catalog", item_type="place", place_id=park["place_id"])
            if row.get("publish_status", "published") == "published"
        ]
        payment_item_id = min(catalog_items) if catalog_items else None
        result = []
        for rule, opens, closes, last in rules:
            activity = Activity(
                activity_id=entry_id(entry["item_id"], session["session_id"], rule["rule_id"]), kind="park_visit",
                item_id=None, satisfies_items=[], loc_id=self.location(park["place_id"]), earliest_start=opens,
                latest_end=closes, last_entry=last, duration_min=duration + POLICY.entry_overhead_min,
                origin="system", entry_only=True,
                evidence=self.facts.reference("place", park["place_id"]) + self.facts.opening_references(rule),
            )
            self.add(activity, title=park["name"], place_id=park["place_id"], **opening_identity(rule),
                     for_item_id=entry["item_id"], entry_only=True,
                     **({"payment_item_id": payment_item_id} if payment_item_id else {}))
            result.append(activity)
        return result

    def program(self, entry, item):
        program = self.facts.get("program", item["program_id"])
        if not usable(program):
            self.gap("sessions", "program_unavailable", entry=entry)
            return
        venue = self.facts.get("place", program["place_id"])
        if venue is not None and not reference_eligible(venue):
            self.gap("location", "session_location_missing", entry=entry)
            return
        rows, reason = sessions_on(self.facts, program["program_id"], self.day)
        sessions = [row for row in rows if usable(row)]
        if not sessions:
            dates = sorted({row["business_date"] for row in self.facts.find("session", program_id=item["program_id"])
                            if reference_eligible(row)})
            self.gap("sessions", reason or "no_sessions_on_date", entry=entry, nearest_known_dates=dates,
                     **({"message": CONFLICT_NOTE} if reason == CONFLICT else {}))
            return
        preference = session_preference(self.document, entry["item_id"], self.day)
        strength = self.document.get("session_preferences", {}).get("strength")
        if preference and strength == "hard":
            timed = [row for row in sessions if dated_minute(row["starts_at"], self.day) is not None]
            sessions = [row for row in timed if in_session_window(preference, dated_minute(row["starts_at"], self.day))]
            if timed and not sessions:
                self.gap("sessions", "no_sessions_in_window", entry=entry, window=preference["window"])
                return
        venue_park = ancestor_park(self.facts, program["place_id"])
        park_entries_by_id = {catalog["place_id"]: candidate for candidate in self.entries if candidate["priority"] in ("must", "want")
                              if (catalog := self.facts.get("catalog", candidate["item_id"])) and catalog["item_type"] == "place"}
        available = 0
        candidate_stage = False
        for session in sessions:
            duration = self.show_durations.for_session(program, session, self.day)
            window = session_window(self.facts, session, self.day, estimated_minutes=duration["minutes"]) if duration else None
            if window is None:
                self.gap("session_time", "session_time_invalid",
                         entry=entry, object_type="session", object_id=session["session_id"], blocking=False)
                continue
            start, end = window
            stage = self.facts.get("place", session["stage_place_id"])
            if stage is not None and not reference_eligible(stage):
                candidate_stage = True
                continue
            available += 1
            regular = session.get("schedule_basis") == "regular"
            park = venue_park or (ancestor_park(self.facts, session["stage_place_id"]) if regular else None)
            location = stage or (venue if regular else None)
            if not park and not usable(location):
                self.gap("location", "session_location_missing", entry=entry)
                continue
            parents = []
            if park:
                if park_entry := park_entries_by_id.get(park["place_id"]):
                    parents = self.parks.get(park["place_id"], [])
                    if not parents:
                        # A required program cannot bypass missing parameters of its requested full park visit.
                        inherited = [gap for gap in self.gaps if gap.get("item_id") == park_entry["item_id"]]
                        for gap in inherited:
                            self.gap(gap["field"], "parent_visit_unavailable", entry=entry, kind=gap["kind"], suggestion=None)
                        if not inherited:
                            self.gap("opening_rules", "parent_visit_unavailable", entry=entry)
                        continue
                else:
                    parents = self.entry_parks(entry, park, session, end - start)
                    if not parents:
                        continue
            schedule_detail = {}
            if session.get("schedule_basis") == "regular":
                schedule_detail = {"schedule_basis": "regular", "regular_rule_ids": session["regular_rule_ids"],
                                   "regular_selection": regular_selection(session)}
                refs = [ref for key in session["regular_rule_ids"] for ref in self.facts.reference(SHOW_KIND, key)]
                primary_sources = {self.facts.get(SHOW_KIND, key)["source_id"] for key in session["regular_rule_ids"]}
                for source_id in sorted(primary_sources - {ref.get("source_id") for ref in refs}):
                    source = self.facts.get("source", source_id)
                    refs.append({"source_id": source_id, "revision": source.get("revision")})
            else:
                refs = self.facts.reference("session", session["session_id"])
            place_id = session["stage_place_id"] or (park or location)["place_id"]
            for parent in parents or [None]:
                parent_id = parent.activity_id if parent else None
                self.add(Activity(
                    activity_id=session_id(session["session_id"], parent_id), kind="session",
                    item_id=entry["item_id"], satisfies_items=[entry["item_id"]],
                    loc_id=self.location(place_id),
                    parent_activity_id=parent_id, fixed_start=start, fixed_end=end,
                    admission_deadline=dated_minute(session.get("admission_deadline"), self.day),
                    earliest_start=start, latest_end=end, duration_min=end - start, origin="basket",
                    policy_penalties=["session_window_hit" if in_session_window(preference, start) else "session_window_miss"]
                    if preference and strength == "soft" else [],
                    evidence=self.facts.reference("program", program["program_id"]) + refs,
                ), title=item["title"], place_id=place_id, session_id=session["session_id"],
                    program_id=program["program_id"], parent_place_id=park["place_id"] if park else None,
                    visit_duration=duration, **schedule_detail)
        if available == 0:
            if candidate_stage:
                self.gap("location", "session_location_missing", entry=entry)
            else:
                self.gap("session_time", "no_usable_session_time", entry=entry)

    def vendor_options(self, entry, vendor_ids, *, food_id=None, excluded=False, extra_items=(), on_the_way=False, variant=None):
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
            place = self.facts.get("place", vendor["place_id"])
            if place is not None and not usable(place):
                continue
            rules = self.opening_rules(vendor["place_id"])
            if not rules and not excluded:
                self.gap("opening_rules", self.opening_gap_reason(vendor["place_id"], "vendor_dated_rule_missing"),
                         entry=entry, object_type="vendor", object_id=vendor_id, blocking=False)
            for rule, opens, closes, last in rules:
                valid.append((vendor, supply, rule, opens, closes, last))
        if excluded:
            for vendor, _, _, opens, closes, last in valid:
                options = self.vendor_visit_options(entry, vendor, opens, closes, last, food_id)
                self.diet_rejected_basket_meals.update(
                    meal["meal"] for meal in self.effective_meals
                    if matches_meal(vendor, entry["item_id"], food_id, meal) and any(
                        basket_visit_fits_meal(meal, start, end, last, estimate["minutes"],
                                              basis=estimate["basis"], estimated_meal=meal_name)
                        for meal_name, start, end, estimate in options))
            self.outcomes[entry["item_id"]] = {"status": "excluded_by_diet", "reason": "excluded_by_diet",
                                               "reason_text": "因忌口未找到合适的菜，未安排"}
            return
        if not valid:
            if unauthorized:
                for vendor in unauthorized:
                    self.gap("entry_authorizations", "backup_vendor_requires_choice", kind="user_info", entry=entry,
                             place_id=vendor["place_id"], vendor_id=vendor["vendor_id"], for_item_id=entry["item_id"])
            else:
                self.gap("diet_unverified" if diet_rejected else "opening_rules",
                         "no_verified_diet_option" if diet_rejected else "no_usable_vendor", entry=entry,
                         rejected_conditions=sorted(set(diet_rejected)))
        if on_the_way and self.prune_vendors:
            valid = self.on_the_way(entry, valid, food_id)
        catalog = self.facts.get("catalog", entry["item_id"])
        for vendor, supply, rule, opens, closes, last in valid:
            self.add_vendor_visit(entry, catalog, vendor, supply, rule, opens, closes, last, food_id, extra_items, variant)

    def on_the_way(self, entry, valid, food_id):
        """篮子里的一道菜能去的店多于 POLICY.basket_dish_vendor_limit 家时，只留离当天行程最顺路的几家（总纲第 6 节）。
        顺路 = 从当天任意两个锚点（起终点、篮子里当天的景点和店）之间插进这家店多绕的直线距离；途中修改时原行程里的店一定保留。"""
        window = daily_window(self.document, self.day)
        day_start, day_end = clock_minute(window["start"]), clock_minute(window["end"])

        def reachable(option, last):
            # 当天出行时段内放得下一次停留（含最晚入店）；关门或时段不合的店不占名额。
            _, start, end, estimate = option
            begin = max(start, day_start)
            return begin + estimate["minutes"] <= min(end, day_end) and (last is None or begin <= last)

        vendors = {}
        for vendor, _, _, opens, closes, last in valid:
            if any(reachable(option, last) for option in self.vendor_visit_options(entry, vendor, opens, closes, last, food_id)):
                vendors.setdefault(vendor["vendor_id"], vendor)
        if len(vendors) <= POLICY.basket_dish_vendor_limit:
            return valid
        anchors = day_anchors(self, value, this_day_only=True)
        booked = self.planned_vendors.get(entry["item_id"], set())

        def detour(vendor):
            place = self.facts.get("place", vendor["place_id"])
            point = gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"]) if place else None
            if point is None:
                return float("inf")
            return min(distance_m(first, point) + distance_m(point, second) - distance_m(first, second)
                       for first in anchors for second in anchors)

        ranked = sorted(vendors.values(), key=lambda vendor: (vendor["vendor_id"] not in booked, detour(vendor), vendor["vendor_id"]))
        kept = {vendor["vendor_id"] for vendor in ranked[:POLICY.basket_dish_vendor_limit]} | booked
        if all(row[0]["vendor_id"] in kept for row in valid):
            return valid
        self.assumptions.append({
            "code": "basket_dish_vendors_pruned", "item_id": entry["item_id"], "available_vendors": len(vendors),
            "vendors": len(kept), "limit": POLICY.basket_dish_vendor_limit,
            "detail": f"能吃到这道菜的店有 {len(vendors)} 家，只安排离当天行程最顺路的 {len(kept)} 家。",
        })
        return [row for row in valid if row[0]["vendor_id"] in kept]

    def vendor_visit_options(self, entry, vendor, opens, closes, last, food_id, extra_items=()):
        place = self.facts.get("place", vendor["place_id"])
        override = self.duration(entry, extra_items)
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
        return options

    def add_vendor_visit(self, entry, catalog, vendor, supply, rule, opens, closes, last, food_id, extra_items=(), variant=None):
        for meal_name, start, end, estimate in self.vendor_visit_options(entry, vendor, opens, closes, last, food_id, extra_items):
            evidence = self.facts.reference("vendor", vendor["vendor_id"]) + self.facts.opening_references(rule)
            if supply:
                evidence += self.facts.reference("supply", supply["supply_id"]) + self.facts.reference("food", food_id)
            identity = eat_id(entry["item_id"], vendor["vendor_id"], rule, self.day, meal_name)
            title = catalog["title"]
            dishes = [self.facts.get("catalog", item_id) for item_id in extra_items]
            if catalog["item_type"] == "vendor" and food_id:
                identity = f"{identity}:{food_id}" + (f":{variant}" if variant else "")
                if variant != "alone":
                    names = [dish["title"] for dish in dishes] or [self.facts.get("food", food_id)["name"]]
                    title = f"{title} · {'、'.join(names)}"
            food_ids = [dish["food_id"] for dish in dishes]
            dining = {"vendor_id": vendor["vendor_id"], "dish_id": dish_identity(food_id, catalog["title"] if food_id else None)}
            if food_ids:
                dish_ids = [dish_identity(dish["food_id"], dish["title"]) for dish in dishes]
                dining["dish_id"] = dish_ids[0]
                if len(dish_ids) > 1:
                    dining["dish_ids"] = dish_ids
            activity = Activity(
                activity_id=identity,
                kind="food" if food_id else "visit", item_id=entry["item_id"],
                satisfies_items=[entry["item_id"], *extra_items],
                loc_id=self.location(vendor["place_id"]), earliest_start=start, latest_end=end, last_entry=last,
                duration_min=estimate["minutes"], origin="basket", evidence=evidence,
                dining=dining,
            )
            self.add(activity, title=title, place_id=vendor["place_id"], vendor_id=vendor["vendor_id"],
                     **opening_identity(rule), supply_id=supply["supply_id"] if supply else None,
                     food_id=food_id, **({"food_ids": food_ids} if len(food_ids) > 1 else {}),
                     visit_duration=estimate, estimated_meal=meal_name,
                     selected_vendor={"vendor_id": vendor["vendor_id"], "place_id": vendor["place_id"],
                                                    "title": self.locations[activity.loc_id].label})

    def pair_dishes_with_vendors(self, assigned):
        """篮子里同时有一道菜和卖这道菜的店：多生成一个“在这家店吃这道菜”的一站，同时算两项（总纲第 6 节，用户 2026-12-09 同意）。
        篮子里卖它的店有几家，每家都生成一站，由求解器挑；去了其中一家，这道菜就只在篮子里的这几家吃，想去的另几家作备选
        （用户 2026-12-12 同意，planner/solver.py companions、alternatives）。这道菜在别家的选项照常保留。"""
        active = {}
        for entry in self.entries:
            item = self.facts.get("catalog", entry["item_id"])
            if (entry["priority"] != "backup" and assigned.get(entry["item_id"], str(self.day)) == str(self.day)
                    and entry["item_id"] not in self.booked_elsewhere
                    and item is not None and item["publish_status"] == "published"):
                active[entry["item_id"]] = item
        vendors = {item["vendor_id"]: item_id for item_id, item in active.items() if item["item_type"] == "vendor"}
        for item_id, item in sorted(active.items()):
            if item["item_type"] != "food" or not usable(self.facts.get("food", item["food_id"])):
                continue
            if self.diet.excludes(self.facts.diet_labels(item["food_id"])):
                continue
            sellers = sorted(((vendors[supply["vendor_id"]], supply["supply_id"]), supply)
                             for supply in self.facts.find("supply", food_id=item["food_id"])
                             if supply["vendor_id"] in vendors and available_supply(self.facts, supply, self.day))
            for (vendor_item, _), supply in sellers:
                self.dish_pairs.setdefault(vendor_item, {}).setdefault(item_id, supply)

    def eat(self, entry, item):
        if item["item_type"] == "vendor":
            pairs = self.dish_pairs.get(entry["item_id"], {})
            if pairs:
                supply = next(iter(pairs.values()))
                self.vendor_options(entry, [(item["vendor_id"], supply)], food_id=supply["food_id"], extra_items=list(pairs))
                # 完整组合太久或有共享菜要在别家吃时，仍可用较小的组合覆盖这家店和能吃到的菜。
                for variant, dishes in partial_dish_sets(pairs, self.dish_pairs, value(self.document, "visit_durations", {})):
                    self.vendor_options(entry, [(item["vendor_id"], pairs[dishes[0]])], food_id=pairs[dishes[0]]["food_id"],
                                        extra_items=dishes, variant=variant)
            if self.diet.keys:
                available = {}
                supplies = self.facts.find("supply", vendor_id=item["vendor_id"])
                for supply in sorted(supplies, key=lambda row: row["supply_id"]):
                    food = self.facts.get("food", supply["food_id"])
                    if usable(food) and available_supply(self.facts, supply, self.day):
                        available.setdefault(supply["food_id"], supply)
                eligible = [supply for food_id, supply in available.items() if not self.diet.excludes(self.facts.diet_labels(food_id))]
                paired = {supply["food_id"]: dish for dish, supply in pairs.items()}
                # 留下只覆盖门店的选项。使用配对菜作饮食依据时，兴趣仍只算门店。
                standalone = [supply for supply in eligible if supply["food_id"] not in paired
                              or sum(paired[supply["food_id"]] in other for other in self.dish_pairs.values()) > 1]
                if eligible:
                    for supply in standalone or eligible[:1]:
                        self.vendor_options(entry, [(item["vendor_id"], supply)], food_id=supply["food_id"],
                                            variant="alone" if supply["food_id"] in paired else None)
                    return
                if available or self.diet.excludes(None):
                    self.vendor_options(entry, [(item["vendor_id"], None)], excluded=True)
                    return
            self.vendor_options(entry, [(item["vendor_id"], None)])
            return
        excluded = self.diet.excludes(self.facts.diet_labels(item["food_id"]))
        supplies = [row for row in self.facts.find("supply", food_id=item["food_id"]) if available_supply(self.facts, row, self.day)]
        if not supplies and not excluded:
            self.gap("supply", "supply_missing", entry=entry)
            return
        self.vendor_options(entry, [(supply["vendor_id"], supply) for supply in supplies], food_id=item["food_id"], excluded=excluded,
                            on_the_way=True)

    def endpoint(self, name):
        if self.document.get(name, {}).get("state") == "unlimited":
            loc = Location(loc_id=f"open:{name}", place_id=None, label=OPEN_ENDPOINT_LABELS[name])
            self.locations[loc.loc_id] = loc
            return loc
        point = value(self.document, name, {})
        place_id = point.get("place_id")
        place = self.facts.get("place", place_id) if place_id else None
        if (place is not None and not reference_eligible(place)) or (
                not place_id and (point.get("lat") is None or point.get("lon") is None)):
            self.gap(name, "location_unresolved", kind="user_info")
            return None
        if place_id:
            return self.locations[self.location(place_id, point["label"])]
        identity = f"coordinates:{point['coordinate_system']}:{point['lat']}:{point['lon']}"
        loc = Location(loc_id=identity, place_id=None, label=point["label"], lon=point["lon"], lat=point["lat"],
                       coordinate_system=point["coordinate_system"])
        self.locations[identity] = loc
        return loc

    def transfer_estimates(self, start, end, report_routes=None):
        modes = effective_value(self.document, "transport_modes")
        pairs = transfer_pairs(self.activities, start, end)
        legs = []
        for origin, destination in pairs:
            if is_open_endpoint(origin) or is_open_endpoint(destination):
                # 不查路，但停靠点本身要能定位：没有坐标的地点和以前一样记路线缺口，不能悄悄排进行程
                stop = next((self.locations[loc] for loc in (origin, destination) if not is_open_endpoint(loc)), None)
                locatable = getattr(self.provider, "locatable", None)
                if stop is not None and not (locatable(stop) if locatable else
                                             gcj02_point(stop.lon, stop.lat, stop.coordinate_system) is not None):
                    self.gap("transfer", "coordinate_unavailable", object_type="location_pair",
                             object_id=f"{origin}->{destination}", from_loc=origin, to_loc=destination, blocking=False)
                    continue
                self.transfers.append(Transfer(date=self.day, from_loc=origin, to_loc=destination, minutes=0,
                                               mode="open_endpoint", walking_m=0, source_ref={"kind": "open_endpoint"}))
                continue
            first, second = self.locations[origin], self.locations[destination]
            legs.append((first, second, transfer_modes(first, second, modes)))
        total = len(legs)
        if report_routes is not None:
            report_routes(0, total)
        prefetch = getattr(self.provider, "prefetch", None)
        if prefetch is not None:
            prefetch(legs, self.day)
        for done, (first, second, selected_modes) in enumerate(legs, 1):
            origin, destination = first.loc_id, second.loc_id
            estimate = self.provider.estimate(first, second, selected_modes, self.day)
            if isinstance(estimate, Gap) and len(selected_modes) < len(modes):
                pruned_modes = [mode for mode in modes if mode not in selected_modes]
                estimate = self.provider.estimate(first, second, pruned_modes, self.day)
            if isinstance(estimate, Gap):
                self.gap("transfer", estimate.reason, object_type="location_pair", object_id=f"{origin}->{destination}",
                         from_loc=origin, to_loc=destination, source_ref=estimate.source_ref, blocking=False)
            else:
                self.transfers.append(Transfer(date=self.day, from_loc=origin, to_loc=destination, minutes=estimate.minutes,
                                               mode=estimate.mode, source_ref=estimate.source_ref,
                                               peak_extra_min=peak_extra_minutes(estimate.mode, estimate.minutes, estimate.source_ref),
                                               walking_m=walking_distance(estimate.mode, estimate.source_ref)))
            if report_routes is not None:
                report_routes(done, total)

    def build(self, *, report_routes=None, basket_dishes=frozenset(), occupied_dishes=frozenset()):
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
        self.pair_dishes_with_vendors(assigned)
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
        add_meal_candidates(self, value=value, diet_issues=diet_issues,
                            basket_dishes=basket_dishes, occupied_dishes=occupied_dishes)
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
            multiday = dates["start_date"] != dates["end_date"]
            self.rests = [Rest(rest_id=rest_id(index, self.day, multiday=multiday), date=self.day, window_start=clock_minute(window["start"]),
                               window_end=clock_minute(window["end"]), duration_min=window["duration_min"])
                          for index, window in enumerate(rest["windows"])]
            self.assumptions.append({"code": "rest_time_only", "detail": "休息只预留时间，不代表有座椅等设施。"})
        start, end = self.endpoint("start_point"), self.endpoint("end_point")
        if self.provider is not None:
            self.transfer_estimates(start, end, report_routes)
        parents = {activity.parent_activity_id for activity in self.activities if activity.parent_activity_id}
        if parents:
            self.assumptions.append({"code": "in_park_transition_estimate", "minutes": POLICY.in_park_transition_min,
                                     "detail": "园内项目间隔为估计缓冲，无路网依据"})
        if any(activity.activity_id in parents and not (activity.park_base_min or activity.park_duration_fixed)
               for activity in self.activities):
            self.assumptions.append({"code": "entry_overhead_estimate", "minutes": POLICY.entry_overhead_min,
                                     "detail": "进出园时间采用策略缓冲，不是现场实测。"})
        if value(self.document, "spiciness") and self.document["spiciness"].get("strength") == "soft":
            self.assumptions.append({"code": "soft_diet_note", "field": "spiciness", "detail": "饮食软偏好未作为硬筛选条件。"})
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
            model_estimates=None, show_estimates=None, report_routes=None, opening_issues=None, prune_vendors: bool = True) -> dict:
    from .multiday import prepare_trip
    from .opening_checks import apply_opening_issues, check_openings

    if opening_issues is None:
        opening_issues = check_openings(entries, document, facts, lodging or {}, replan)

    snapshot = prepare_trip(snapshot_id, entries, document, groups, day, facts, None if opening_issues else provider,
                            lodging=lodging or {}, expense_context=expense_context, weather=None if opening_issues else weather,
                            replan=replan, lodging_failures=lodging_failures, provisional=provisional or bool(opening_issues),
                            model_estimates=model_estimates, show_estimates=show_estimates, report_routes=report_routes,
                            prune_vendors=prune_vendors)
    if opening_issues:
        apply_opening_issues(snapshot, opening_issues)
    elif any(entry["priority"] == "want" for entry in entries):
        for issue in check_openings(entries, document, facts, lodging or {}, replan, priority="want"):
            if issue["confirmed"] and snapshot["outcomes"].get(issue["item_id"], {}).get("status") != "alternative_not_used":
                dates = "、".join(day["date"] for day in issue["days"])
                reason = ("按现有开放规则休息" if all(day["reason"] == "closed" for day in issue["days"])
                          else "在你可游览的时段内没有可用营业段")
                snapshot["outcomes"][issue["item_id"]] = {"status": "outside_opening_hours", "reason": "opening_hours",
                                                          "reason_text": f"{dates} {reason}。"}
    snapshot["gaps"] = [gap for gap in snapshot["gaps"]
                        if not (gap["reason"] == "place_closed" and gap["requirement"] == "advisory")]
    snapshot["coverage_exceptions"] = list(coverage_exceptions)
    snapshot["interest_snapshot_id"] = interest_snapshot_id
    if snapshot["planner_input"]:
        add_scoring_inputs(snapshot, coverage_exceptions, interest_snapshot_id)
    return snapshot


def add_scoring_inputs(snapshot, coverage_exceptions, interest_snapshot_id):
    from bianliang.planner.contract import default_rests
    from bianliang.planning.costs import paid_items, planner_costs
    from bianliang.planning.replan import preserved
    from bianliang.planning.weather_rules import HOT_REST_WINDOW, classify_weather, hot_rest, hot_rest_id, rest_is_unset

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
    weather = {row["date"]: classify_weather(row) for row in snapshot["weather"]}
    if not walking_hard:
        reduce_walking |= {day for day, rule in weather.items() if rule.rainy or rule.hot}
    hot_dates = {day for day, rule in weather.items() if rule.hot}
    if rest_is_unset(document):
        history = [row for row in preserved(context) if row["kind"] == "rest"] if context else []
        free_days = set(value(document, "free_days", []) or [])
        restless = []
        for day in days:
            dated_history = [row for row in history if row["date"] == str(day.date)]
            if problem["pace"] == "relaxed" and str(day.date) in free_days and is_open_endpoint(day.start.loc_id):
                restless.append(str(day.date))
                continue  # 起点不固定的自由活动日没有实际停靠点，默认休息无处安放（总纲第 10 节）
            if problem["pace"] != "relaxed":
                if str(day.date) in hot_dates and not any(row["activity_id"] == hot_rest_id(day) for row in dated_history):
                    snapshot["rests"].append(hot_rest(day).model_dump(mode="json"))
                continue
            counted = sum(row["end"] - row["start"] for row in dated_history if row["end"] - row["start"] >= 30
                          and context["states"].get(row["activity_id"], {}).get("state") != "skipped")
            remaining = 60 - counted - sum(row["duration_min"] for row in snapshot["rests"] if row["date"] == str(day.date)
                                           and row["duration_min"] >= 30)
            reserved = {row["activity_id"] for row in dated_history}
            preferred = HOT_REST_WINDOW if str(day.date) in hot_dates else None
            snapshot["rests"].extend(rest.model_dump(mode="json") for rest in default_rests(day, remaining, reserved, preferred))
        if problem["pace"] == "relaxed":
            detail = ("轻松节奏每天预留共 60 分钟休息，其他日期优先安排在 12:00–17:00。" if hot_dates
                      else "轻松节奏每天预留共 60 分钟休息，优先安排在 12:00–17:00。")
            if restless:
                days_text = "、".join(f"{int(day[5:7])}月{int(day[8:10])}日" for day in restless)
                detail += f"{days_text}整天自由活动、没有固定出发地点，不排默认休息。"
            snapshot["assumptions"].append({"code": "default_rest", "detail": detail})
    costs = planner_costs(snapshot)
    active_exceptions = [row for row in coverage_exceptions if row["group"] in problem["participating_groups"]]
    problem.update(coverage_exceptions=active_exceptions, interest_snapshot_id=interest_snapshot_id,
                   is_replan=bool(context), covered_items=snapshot.get("covered_items", []),
                   paid_items=paid_items(snapshot.get("expense_context")),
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
