from collections import Counter

from bianliang.content.diet import DishDiet
from bianliang.content.opening import matches_opening
from bianliang.content.show_schedule import regular_selection, sessions_on
from bianliang.planner.contract import PlannerInput, ScheduledActivity, is_open_endpoint
from bianliang.planner.meals import covers_meal_window, matches_meal_need, meal_satisfied, serves_meal
from bianliang.planner.policy import POLICY, POLICY_VERSION, STAGED_POLICY_VERSIONS
from bianliang.planner.traffic import peak_extra
from bianliang.planning.availability import dated_minute, opening_window, session_window
from bianliang.planning.facts import Facts
from bianliang.planning.meals import MEAL_LABELS, MEAL_OMISSION_TEXT, assigned_meal, effective_meals
from bianliang.planning.park_durations import ancestor_park
from bianliang.planning.prepare import diet_issues, in_session_window, session_preference, value
from bianliang.requirements.fields import budget_categories


class Review:
    def __init__(self, snapshot, schedule):
        self.snapshot = snapshot
        self.problem = PlannerInput.model_validate(snapshot["planner_input"])
        self.day = self.problem.day.date
        self.facts = snapshot["facts"]
        self.opening_facts = Facts(self.facts)
        self.document = snapshot["document"]
        self.diet = DishDiet(self.document)
        self.activities = {a.activity_id: a for a in self.problem.activities}
        self.details = snapshot["activity_details"]
        self.rests = {rest.rest_id: rest for rest in self.problem.rests}
        self.schedule = [ScheduledActivity.model_validate(row) for row in schedule]
        self.rows = {row.activity_id: row for row in self.schedule}
        self.issues = []

    def issue(self, code, row=None, item_id=None, **detail):
        issue = {"code": code, "detail": detail}
        if row is not None:
            issue["activity_id"] = row.activity_id
        if item_id is not None:
            issue["item_id"] = item_id
        self.issues.append(issue)

    def fact(self, kind, identity):
        return self.facts.get(kind, {}).get(str(identity))

    def check_interval(self, row, activity):
        if activity.fixed_start is not None and (row.start != activity.fixed_start or row.end != activity.fixed_end):
            self.issue("fixed_activity_changed", row)
        day = next(day for day in self.problem.trip_days if day.date == (activity.date or self.problem.day.date))
        self.day = day.date
        if row.date is not None and row.date != self.day:
            self.issue("activity_date", row)
        if row.start >= row.end or row.start < day.window_start or row.end > day.window_end:
            self.issue("day_window", row)
        if row.start < activity.earliest_start or row.end > activity.latest_end:
            self.issue("activity_window", row)
        if activity.last_entry is not None and row.start > activity.last_entry:
            self.issue("last_entry", row)
        if row.end - row.start < activity.duration_min or (
                (activity.kind != "park_visit" or activity.park_duration_fixed) and row.end - row.start != activity.duration_min):
            self.issue("activity_duration", row)
        detail = self.details[row.activity_id]
        if detail.get("opening_rule_id"):
            rules = self.opening_facts.opening(detail["place_id"], self.day)
            rule = next((rule for rule in rules if matches_opening(rule, detail)), None)
            if rule is None:
                self.issue("opening_date", row)
                return
            window = opening_window(self.opening_facts, rule, self.day)
            if window is None or row.start < window[0] or row.end > window[1]:
                self.issue("opening_window", row)
            if window is not None and window[2] is not None and row.start > window[2]:
                self.issue("last_entry", row)
        if activity.item_id and activity.kind in ("park_visit", "visit", "food"):
            for item_id in activity.satisfies_items or [activity.item_id]:
                duration = value(self.document, "visit_durations", {}).get(item_id)
                if duration and row.end - row.start < duration["minutes"]:
                    self.issue("user_duration", row, item_id)

    def check_session(self, row, activity):
        detail = self.details[row.activity_id]
        session = self.fact("session", detail.get("session_id"))
        program = self.fact("program", detail.get("program_id"))
        if detail.get("schedule_basis") == "regular" and program:
            rows, _ = sessions_on(self.opening_facts, program["program_id"], self.day)
            session = next((candidate for candidate in rows if candidate["session_id"] == detail["session_id"]
                            and candidate.get("regular_rule_ids") == detail.get("regular_rule_ids")
                            and regular_selection(candidate) == detail.get("regular_selection")), None)
        if session is None or session["business_date"] != self.day.isoformat():
            self.issue("session_date", row)
            return
        start = dated_minute(session["starts_at"], self.day)
        duration = detail.get("visit_duration") or {}
        minutes = duration.get("minutes") if duration.get("basis") in (
            "program_evidence", "similar_programs", "model_estimate", "type_default") else None
        if (session_window(self.opening_facts, session, self.day, estimated_minutes=minutes) != (row.start, row.end)
                or (row.start, row.end) != (activity.fixed_start, activity.fixed_end)):
            self.issue("session_time", row)
        preference = session_preference(self.document, activity.item_id, self.day)
        if preference and self.document["session_preferences"].get("strength") == "hard" and not in_session_window(preference, start):
            self.issue("session_preferences", row, activity.item_id)
        park = ancestor_park(self.opening_facts, program["place_id"]) if program else None
        if not park and detail.get("schedule_basis") == "regular":
            park = ancestor_park(self.opening_facts, session["stage_place_id"])
        parent = self.rows.get(activity.parent_activity_id)
        if park:
            if parent is None or self.details[parent.activity_id].get("place_id") != park["place_id"]:
                self.issue("session_parent_missing", row)
        elif activity.parent_activity_id:
            self.issue("unexpected_session_parent", row)
        deadline = dated_minute(session.get("admission_deadline"), self.day)
        if parent is not None and deadline is not None and parent.start > deadline:
            self.issue("session_admission_deadline", row)

    def check_project_parent(self, row, activity):
        parent = self.rows.get(activity.parent_activity_id)
        if parent is None or parent.start > row.start or row.end > parent.end:
            self.issue(f"{activity.kind}_outside_park", row)
        if activity.kind == "meal" and diet_issues(self.document, {}):
            self.issue("diet_unverified", row)
        if parent and activity.kind == "visit":
            place = self.fact("place", self.details[row.activity_id]["place_id"])
            park = ancestor_park(self.opening_facts, place.get("parent_place_id")) if place else None
            if park is None or self.details[parent.activity_id].get("place_id") != park["place_id"]:
                self.issue("visit_parent_missing", row)

    def check_park(self, row, activity):
        children = [child for child in self.schedule if child.activity_id in self.activities
                    and self.activities[child.activity_id].parent_activity_id == row.activity_id]
        children.sort(key=lambda child: child.start)
        if any(self.activities[child.activity_id].kind != "meal" for child in children) and not activity.park_duration_fixed:
            span = max(child.end for child in children) - children[0].start + (activity.park_base_min or POLICY.entry_overhead_min)
            if row.end - row.start < max(activity.duration_min, span):
                self.issue("park_session_span", row)
        elif activity.park_empty_min is not None and row.end - row.start < activity.park_empty_min:
            self.issue("park_empty_duration", row)
        for left, right in zip(children, children[1:]):
            if right.start < left.end + POLICY.in_park_transition_min:
                self.issue("in_park_transition", right)
        if activity.entry_only:
            detail = self.details[row.activity_id]
            authorized = any(authorization["place_id"] == detail["place_id"] and authorization["date"] == self.day.isoformat()
                             and authorization["for_item_id"] == detail["for_item_id"]
                             for authorization in value(self.document, "entry_authorizations", []))
            if not authorized:
                self.issue("entry_not_authorized", row)
            if not children or any(self.activities[child.activity_id].item_id != detail["for_item_id"] for child in children):
                self.issue("entry_scope", row)

    def check_interests(self):
        selected = Counter(item for row in self.schedule if (activity := self.activities.get(row.activity_id))
                           and activity.origin == "basket" for item in activity.satisfies_items)
        selected.update(self.snapshot.get("covered_items", []))
        for entry in self.snapshot["entries"]:
            count = selected[entry["item_id"]]
            if self.snapshot.get("outcomes", {}).get(entry["item_id"], {}).get("reason") == "excluded_by_diet" and not count:
                continue
            if entry["priority"] == "must" and count == 0:
                self.issue("must_not_scheduled", item_id=entry["item_id"])
            if entry["priority"] == "backup" and count:
                self.issue("backup_used", item_id=entry["item_id"])
            if count > 1:
                self.issue("item_repeated", item_id=entry["item_id"])
        groups = {entry["interest_group"] for entry in self.snapshot["entries"] if entry["priority"] in ("must", "want")}
        if not groups and not self.snapshot.get("replan"):
            self.issue("no_participating_interests")
        if groups != set(self.snapshot["participating_groups"]):
            self.issue("participating_groups_mismatch")
        eligible_entries = [entry for entry in self.snapshot["entries"] if
                            self.snapshot.get("outcomes", {}).get(entry["item_id"], {}).get("reason") != "excluded_by_diet"]
        groups = {entry["interest_group"] for entry in eligible_entries if entry["priority"] in ("must", "want")}
        exceptions = [row for row in self.snapshot.get("coverage_exceptions", []) if row["group"] in self.problem.participating_groups]
        if [row.model_dump() for row in self.problem.coverage_exceptions] != exceptions:
            self.issue("coverage_exceptions_mismatch")
        exempt = {row["group"] for row in exceptions if row["status"] == "active"
                  and row["interest_snapshot_id"] == self.snapshot.get("interest_snapshot_id")}
        enforce_coverage = self.problem.policy_version not in STAGED_POLICY_VERSIONS or not self.snapshot.get("replan")
        if enforce_coverage and exempt and not any(selected[entry["item_id"]] and entry["priority"] in ("must", "want") for entry in self.snapshot["entries"]):
            self.issue("no_interest_covered")
        for group in sorted(groups - exempt) if enforce_coverage else []:
            if not any(selected[entry["item_id"]] and entry["interest_group"] == group and entry["priority"] in ("must", "want")
                       for entry in self.snapshot["entries"]):
                self.issue("group_not_covered", group=group)
        sessions = [self.details[row.activity_id]["session_id"] for row in self.schedule
                    if row.activity_id in self.activities and self.activities[row.activity_id].kind == "session"]
        if len(sessions) != len(set(sessions)):
            self.issue("session_repeated")
        for options in self.problem.required_options:
            if sum(identity in self.rows for identity in options) != 1:
                self.issue("commitment_not_scheduled", options=options)
        for activity in self.problem.activities:
            if not activity.optional and activity.activity_id not in self.rows:
                self.issue("required_activity_missing", activity_id=activity.activity_id)
        replan = self.snapshot.get("replan")
        if replan:
            from bianliang.planning.replan import booked_interval, booked_session, booked_slot, booked_vendor
        for commitment in self.snapshot.get("commitments", []):
            if commitment["kind"] not in ("booked_session", "booked_activity"):
                continue
            matching = [row for row in self.schedule if (activity := self.activities.get(row.activity_id))
                        and commitment["item_id"] in activity.satisfies_items]
            if len(matching) != 1:
                self.issue("commitment_not_scheduled", commitment_id=commitment["commitment_id"])
                continue
            row = matching[0]
            activity = self.activities[row.activity_id]
            # A replan keeps an activity booking at its confirmed times, shop and session, even if a candidate lost the lock.
            booked = booked_slot(replan, commitment) if replan else None
            shop, session = (booked_vendor(booked), booked_session(booked)) if booked else (None, None)
            if (str(activity.date or self.problem.day.date) != commitment["date"]
                    or (commitment["kind"] == "booked_session" and self.details[row.activity_id].get("session_id") != commitment["session_id"])
                    or (booked and (row.start, row.end) != booked_interval(replan, booked))
                    or (shop and self.details[row.activity_id].get("vendor_id") != shop)
                    or (session and self.details[row.activity_id].get("session_id") != session)):
                self.issue("commitment_mismatch", row)

    def check_route(self):
        for day in self.problem.trip_days:
            self.check_day_route(day)
            options = [row for row in self.rests.values() if row.default and row.date == day.date]
            defaults = [row.duration_min for row in options if row.rest_id in self.rows]
            allowed = ([options[0].duration_min],) if len(options) == 1 else ([60], [30, 30])
            if options and defaults not in allowed:
                self.issue("default_rest_missing", date=str(day.date))
        for identity, rest in self.rests.items():
            optional = self.problem.policy_version == POLICY_VERSION and rest.optional
            if not rest.default and not optional and identity not in self.rows:
                self.issue("rest_missing", rest_id=identity)

    def check_day_route(self, day):
        dated = {identity for identity, activity in self.activities.items()
                 if (activity.date or self.problem.day.date) == day.date}
        dated.update(identity for identity, rest in self.rests.items() if (rest.date or self.problem.day.date) == day.date)
        top = sorted([row for row in self.schedule if row.activity_id in self.rests or
                      (row.activity_id in self.activities and self.activities[row.activity_id].parent_activity_id is None)],
                     key=lambda row: (row.start, row.end, row.activity_id))
        top = [row for row in top if row.activity_id in dated]
        if self.problem.policy_version in STAGED_POLICY_VERSIONS:
            stops = [self.activities[row.activity_id] for row in top if row.activity_id in self.activities]
            if self.problem.pace == "relaxed" and sum(row.origin != "system" or row.kind != "meal" for row in stops) > 4:
                self.issue("relaxed_stop_cap", date=str(day.date))
            if day.date in self.problem.free_days and any(row.activity_id in dated and (activity := self.activities.get(row.activity_id))
                                                         and activity.origin == "basket" and activity.satisfies_items
                                                         for row in self.schedule):
                self.issue("free_day_has_interest", date=str(day.date))
        estimates = {(transfer.from_loc, transfer.to_loc): transfer for transfer in self.problem.transfers
                     if (transfer.date or self.problem.day.date) == day.date}

        def can_reach(origin, destination, departure, deadline):
            if origin == destination:
                return departure <= deadline
            leg = estimates.get((origin, destination))
            return leg is not None and departure + leg.minutes + peak_extra(leg.peak_extra_min, departure) <= deadline

        previous_end, location = day.window_start, day.start.loc_id
        for row in top:
            if row.start < previous_end:
                self.issue("top_level_overlap", row)
            if row.activity_id in self.rests:
                rest = self.rests[row.activity_id]
                if (is_open_endpoint(location) or row.start < max(rest.window_start, day.window_start)
                        or row.end > min(rest.window_end, day.window_end)
                        or row.end - row.start != rest.duration_min or (row.date and row.date != day.date)):
                    self.issue("rest_window", row)
            else:
                activity = self.activities[row.activity_id]
                if not can_reach(location, activity.loc_id, previous_end, row.start):
                    self.issue("transfer_interval", row, from_loc=location, to_loc=activity.loc_id)
                location = activity.loc_id
            previous_end = row.end
        if not can_reach(location, day.end.loc_id, previous_end, day.window_end):
            self.issue("end_transfer", from_loc=location, to_loc=day.end.loc_id, date=str(day.date))

    def check_diet(self, row, activity):
        vendor_id = self.details[row.activity_id].get("vendor_id")
        if vendor_id or activity.kind in ("meal", "food"):
            detail = self.details[row.activity_id]
            if any(self.diet.excludes(self.opening_facts.diet_labels(food_id)) for food_id in detail.get("food_ids") or [detail.get("food_id")]):
                self.issue("excluded_by_diet", row)
        if not vendor_id:
            return
        vendor = self.fact("vendor", vendor_id)
        if vendor is None or diet_issues(self.document, vendor):
            self.issue("diet_unverified", row)
        backups = {item["vendor_id"] for entry in self.snapshot["entries"] if entry["priority"] == "backup"
                   if (item := self.fact("catalog", entry["item_id"])) and item["item_type"] == "vendor"}
        necessary_food = activity.kind == "food" and any(
            authorization["place_id"] == vendor["place_id"] and authorization["date"] == self.day.isoformat()
            and authorization["for_item_id"] == activity.item_id
            for authorization in value(self.document, "entry_authorizations", [])
        ) if vendor else False
        if vendor_id in backups and not necessary_food:
            self.issue("backup_vendor_used", row)

    def meal_coverage(self, reasons=None):
        result = []
        from bianliang.planning.visit_durations import matches_meal

        current = self.problem.policy_version in STAGED_POLICY_VERSIONS
        missing_vendors = {(gap["date"], gap.get("meal")): ("meal_no_vendor" if gap["reason"] == "no_usable_meal_vendor" else gap["reason"])
                           for gap in self.snapshot.get("gaps", []) if gap["reason"] in ("no_usable_meal_vendor", "diet_no_verified_dish")}
        meal_options = {(day.date, meal["meal"]): meal for day in self.problem.trip_days
                        for meal in effective_meals(self.document, day.date)}
        needs = {need.need_id: need for need in self.problem.meal_needs}
        assigned = {}
        for row in self.schedule:
            activity = self.activities.get(row.activity_id)
            day = (activity.date if activity else None) or self.problem.day.date
            candidates = activity.satisfies_meals if activity else []
            slot = assigned_meal(row, candidates, day, needs)
            if slot is None:
                continue
            need = needs.get(slot)
            if not need or not matches_meal_need(need, day, candidates) or not all(covers_meal_window(need, row.start, row.end)):
                self.issue("meal_not_authorized", row, need_id=slot)
                continue
            assigned[row.activity_id] = slot
        defaults = self.document.get("meal_authorizations", {}).get("state", "unset") == "unset"
        # 本次排程的时段（途中重排时是剩下的时段）。
        windows = {day.date: (day.window_start, day.window_end) for day in self.problem.trip_days}
        for meal in self.problem.meal_needs:
            start, end = windows.get(meal.date, (meal.window_start, meal.window_end))
            outside = max(start, meal.window_start) >= min(end, meal.window_end)
            # 没设置吃饭时按默认三顿；饭点和这天出游时间完全不重叠的那顿（如 9 点出发时的早饭）不列为未安排。
            if current and outside and defaults:
                continue
            basket, system = [], []
            for row in self.schedule:
                activity = self.activities.get(row.activity_id)
                if assigned.get(row.activity_id) != meal.need_id:
                    continue
                detail = self.details[row.activity_id]
                if activity.kind != "meal" or not activity.parent_activity_id:
                    vendor = self.fact("vendor", detail.get("vendor_id"))
                    if vendor is None or not serves_meal(vendor["meal_periods"], meal.meal):
                        continue
                    option = meal_options.get((meal.date, meal.meal), {"meal": meal.meal, "substitutions": []})
                    if activity.kind != "meal" and not matches_meal(vendor, activity.item_id, detail.get("food_id"), option):
                        continue
                (system if activity.kind == "meal" else basket).append(row.activity_id)
            covered = basket + system
            satisfied = meal_satisfied(len(basket), len(system), current)
            if not satisfied and (meal.required or covered or not current):
                self.issue("meal_not_satisfied" if not covered else "meal_repeated", need_id=meal.need_id)
            row = {"need_id": meal.need_id, "date": meal.date.isoformat(), "meal": meal.meal,
                   "activity_ids": covered, "satisfied": satisfied}
            if current and not covered:
                outside_reason = "meal_outside_replan" if self.snapshot.get("replan") else "meal_outside_window"
                reason = outside_reason if outside else (
                    missing_vendors.get((row["date"], meal.meal)) or (reasons or {}).get(meal.need_id, "meal_not_fit"))
                if reason == "meal_not_fit" and any(needs[slot].date == meal.date and slot != meal.need_id
                        and self.rows[identity].start < meal.window_end and self.rows[identity].end > meal.window_start
                        for identity, slot in assigned.items()):
                    reason = "meal_overlap"
                row.update(reason=reason, reason_text=MEAL_OMISSION_TEXT[reason].format(MEAL_LABELS[meal.meal]))
            result.append(row)
        for row in self.schedule:
            activity = self.activities.get(row.activity_id)
            if activity and activity.kind == "meal" and not any(row.activity_id in meal["activity_ids"] for meal in result):
                self.issue("meal_not_authorized", row)
        return result

    def check_costs_and_walking(self):
        from bianliang.expenses.calculation import calculate
        from bianliang.planning.costs import candidate_costs
        from bianliang.planning.presentation import candidate_days

        budget = value(self.document, "budget")
        hard_budget = budget and self.document["budget"].get("strength") == "hard"
        recommended_stay = any(row.get("selection") == "system_recommended" for row in self.snapshot.get("overnights", []))
        if hard_budget or (budget and recommended_stay):
            costs = candidate_costs(self.snapshot, candidate_days(self.snapshot, self.schedule))
            checked = calculate(self.document, (self.snapshot.get("expense_context") or {}).get("records", []), costs)
            if hard_budget and not checked["complete"]:
                self.issue("budget_incomplete", unknown_items=[row for row in costs["items"] if not row["known"]],
                           unknown_outstanding=checked["unknown_outstanding"])
            if checked["budget_exceeded"] and (hard_budget or "lodging" in budget_categories(checked["included_categories"])):
                self.issue("budget_exceeded", known_minor=checked["estimated_total_minor"],
                           cap_minor=checked["cap_minor"], remaining_minor=checked["remaining_minor"])
        if self.problem.policy_version not in STAGED_POLICY_VERSIONS and value(self.document, "walking_limit") and self.document["walking_limit"].get("strength") == "hard":
            self.issue("walking_unverified")
        if self.problem.walking_hard:
            for day, planned in zip(self.problem.trip_days, candidate_days(self.snapshot, self.schedule)):
                meters = sum(leg["estimate"].get("walking_m") or 0 for leg in planned["transfers"]
                             if leg["estimate"] is not None)
                if meters > self.problem.walking_limit_m:
                    self.issue("walking_limit_exceeded", date=str(day.date), meters=meters, limit_m=self.problem.walking_limit_m)

    def run(self):
        counts = Counter(row.activity_id for row in self.schedule)
        for identity, count in counts.items():
            if count > 1:
                self.issue("activity_repeated", self.rows[identity])
        for row in self.schedule:
            activity = self.activities.get(row.activity_id)
            if activity is None:
                if row.activity_id not in self.rests:
                    self.issue("unknown_activity", row)
                continue
            self.check_interval(row, activity)
            if activity.kind == "session":
                self.check_session(row, activity)
            if activity.parent_activity_id:
                self.check_project_parent(row, activity)
            if activity.kind == "park_visit":
                self.check_park(row, activity)
            self.check_diet(row, activity)
        self.check_interests()
        self.check_route()
        self.meal_coverage()
        self.check_costs_and_walking()
        return {"confirmable": not self.issues, "issues": self.issues}


def review(fact_snapshot: dict, schedule: list) -> dict:
    return Review(fact_snapshot, schedule).run()


def meal_coverage(fact_snapshot: dict, schedule: list, reasons=None) -> list:
    return Review(fact_snapshot, schedule).meal_coverage(reasons)
