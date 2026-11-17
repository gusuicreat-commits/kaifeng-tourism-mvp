from collections import Counter

from bianliang.planner.contract import PlannerInput, ScheduledActivity
from bianliang.planner.meals import serves_meal
from bianliang.planner.policy import POLICY
from bianliang.planning.availability import dated_minute
from bianliang.planning.prepare import diet_issues, in_session_window, session_preference, value


class Review:
    def __init__(self, snapshot, schedule):
        self.snapshot = snapshot
        self.problem = PlannerInput.model_validate(snapshot["planner_input"])
        self.day = self.problem.day.date
        self.facts = snapshot["facts"]
        self.document = snapshot["document"]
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
        day = self.problem.day
        if row.start >= row.end or row.start < day.window_start or row.end > day.window_end:
            self.issue("day_window", row)
        if row.start < activity.earliest_start or row.end > activity.latest_end:
            self.issue("activity_window", row)
        if activity.last_entry is not None and row.start > activity.last_entry:
            self.issue("last_entry", row)
        if row.end - row.start < activity.duration_min or (activity.kind != "park_visit" and row.end - row.start != activity.duration_min):
            self.issue("activity_duration", row)
        detail = self.details[row.activity_id]
        if detail.get("opening_rule_id"):
            rule = self.fact("opening_rule", detail["opening_rule_id"])
            if rule is None or rule["business_date"] != self.day.isoformat():
                self.issue("opening_date", row)
                return
            opens = dated_minute(rule["opens_at"], self.day)
            closes = dated_minute(rule["closes_at"], self.day, closing=True)
            last = dated_minute(rule["last_entry_at"], self.day)
            if opens is None or closes is None or row.start < opens or row.end > closes:
                self.issue("opening_window", row)
            if rule["last_entry_at"] is not None and (last is None or row.start > last):
                self.issue("last_entry", row)
        if activity.item_id and activity.kind in ("park_visit", "visit", "food"):
            duration = value(self.document, "visit_durations", {}).get(activity.item_id)
            if not duration or row.end - row.start < duration["minutes"]:
                self.issue("user_duration", row, activity.item_id)

    def ancestor_park(self, place_id):
        seen = set()
        while place_id and place_id not in seen:
            seen.add(place_id)
            place = self.fact("place", place_id)
            if place is None:
                return None
            if place["place_type"] in ("scenic", "night_visit"):
                return place_id
            place_id = place["parent_place_id"]
        return None

    def check_session(self, row, activity):
        detail = self.details[row.activity_id]
        session = self.fact("session", detail.get("session_id"))
        program = self.fact("program", detail.get("program_id"))
        if session is None or session["business_date"] != self.day.isoformat():
            self.issue("session_date", row)
            return
        start = dated_minute(session["starts_at"], self.day)
        end = dated_minute(session["ends_at"], self.day, closing=True)
        if row.start != start or row.end != end or row.start != activity.fixed_start or row.end != activity.fixed_end:
            self.issue("session_time", row)
        preference = session_preference(self.document, activity.item_id, self.day)
        if preference and self.document["session_preferences"].get("strength") == "hard" and not in_session_window(preference, start):
            self.issue("session_preferences", row, activity.item_id)
        park_id = self.ancestor_park(program["place_id"]) if program else None
        parent = self.rows.get(activity.parent_activity_id)
        if park_id:
            if parent is None or self.details[parent.activity_id].get("place_id") != park_id:
                self.issue("session_parent_missing", row)
        elif activity.parent_activity_id:
            self.issue("unexpected_session_parent", row)
        if activity.parent_activity_id and (parent is None or parent.start > row.start or row.end > parent.end):
            self.issue("session_outside_park", row)

    def check_park(self, row, activity):
        children = [child for child in self.schedule if child.activity_id in self.activities
                    and self.activities[child.activity_id].parent_activity_id == row.activity_id]
        children.sort(key=lambda child: child.start)
        if children:
            span = children[-1].end - children[0].start + POLICY.entry_overhead_min
            if row.end - row.start < max(activity.duration_min, span):
                self.issue("park_session_span", row)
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
        for entry in self.snapshot["entries"]:
            count = selected[entry["item_id"]]
            if entry["priority"] == "must" and count == 0:
                self.issue("must_not_scheduled", item_id=entry["item_id"])
            if entry["priority"] == "backup" and count:
                self.issue("backup_used", item_id=entry["item_id"])
            if count > 1:
                self.issue("item_repeated", item_id=entry["item_id"])
        groups = {entry["interest_group"] for entry in self.snapshot["entries"] if entry["priority"] in ("must", "want")}
        if not groups:
            self.issue("no_participating_interests")
        if groups != set(self.snapshot["participating_groups"]):
            self.issue("participating_groups_mismatch")
        for group in sorted(groups):
            if not any(selected[entry["item_id"]] and entry["interest_group"] == group and entry["priority"] in ("must", "want")
                       for entry in self.snapshot["entries"]):
                self.issue("group_not_covered", group=group)
        sessions = [self.details[row.activity_id]["session_id"] for row in self.schedule
                    if row.activity_id in self.activities and self.activities[row.activity_id].kind == "session"]
        if len(sessions) != len(set(sessions)):
            self.issue("session_repeated")

    def check_route(self):
        top = sorted([row for row in self.schedule if row.activity_id in self.rests or
                      (row.activity_id in self.activities and self.activities[row.activity_id].parent_activity_id is None)],
                     key=lambda row: (row.start, row.end, row.activity_id))
        estimates = {(transfer.from_loc, transfer.to_loc): transfer.minutes for transfer in self.problem.transfers}
        previous_end, location = self.problem.day.window_start, self.problem.day.start.loc_id
        for row in top:
            if row.start < previous_end:
                self.issue("top_level_overlap", row)
            if row.activity_id in self.rests:
                rest = self.rests[row.activity_id]
                if row.start < rest.window_start or row.end > rest.window_end or row.end - row.start != rest.duration_min:
                    self.issue("rest_window", row)
            else:
                activity = self.activities[row.activity_id]
                transfer = 0 if location == activity.loc_id else estimates.get((location, activity.loc_id))
                if transfer is None or row.start < previous_end + transfer:
                    self.issue("transfer_interval", row, from_loc=location, to_loc=activity.loc_id)
                location = activity.loc_id
            previous_end = row.end
        transfer = 0 if location == self.problem.day.end.loc_id else estimates.get((location, self.problem.day.end.loc_id))
        if transfer is None or previous_end + transfer > self.problem.day.window_end:
            self.issue("end_transfer", from_loc=location, to_loc=self.problem.day.end.loc_id)
        for identity in self.rests:
            if identity not in self.rows:
                self.issue("rest_missing", rest_id=identity)

    def check_diet(self, row, activity):
        vendor_id = self.details[row.activity_id].get("vendor_id")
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

    def meal_coverage(self):
        result = []
        authorization = value(self.document, "meal_authorizations", {})
        for meal in self.problem.meal_needs:
            covered = []
            for row in self.schedule:
                activity = self.activities.get(row.activity_id)
                if activity is None:
                    continue
                vendor = self.fact("vendor", self.details[row.activity_id].get("vendor_id"))
                if vendor is None or not serves_meal(vendor["meal_periods"], meal.meal):
                    continue
                if activity.kind == "food" and not any(sub["date"] == self.day.isoformat() and sub["meal"] == meal.meal
                                                       and sub["item_id"] == activity.item_id
                                                       for sub in authorization.get("snack_substitutions", [])):
                    continue
                if row.start >= meal.window_start and row.end <= meal.window_end and row.end - row.start >= meal.stay_min:
                    covered.append(row.activity_id)
            if len(covered) != 1:
                self.issue("meal_not_satisfied" if not covered else "meal_repeated", need_id=meal.need_id)
            result.append({"need_id": meal.need_id, "date": meal.date.isoformat(), "meal": meal.meal,
                           "activity_ids": covered, "satisfied": len(covered) == 1})
        for row in self.schedule:
            activity = self.activities.get(row.activity_id)
            if activity and activity.kind == "meal" and not any(row.activity_id in meal["activity_ids"] for meal in result):
                self.issue("meal_not_authorized", row)
        return result

    def check_costs_and_walking(self):
        unknown = [row.activity_id for row in self.schedule if row.activity_id in self.activities
                   and not self.activities[row.activity_id].cost.known]
        budget = value(self.document, "budget")
        if budget and self.document["budget"].get("strength") == "hard":
            # Transfer prices are also unknown in S5; recorded spending cannot complete a future estimate.
            if unknown or "local_transport" in budget["categories"]:
                self.issue("budget_incomplete", unknown_items=unknown)
            else:
                amount = sum(self.activities[row.activity_id].cost.amount_minor or 0 for row in self.schedule
                             if row.activity_id in self.activities)
                cap = budget["amount_minor"] * (value(self.document, "party")["size"] if budget["per"] == "person" else 1)
                if amount > cap:
                    self.issue("budget_exceeded", known_minor=amount, cap_minor=cap)
        if value(self.document, "walking_limit") and self.document["walking_limit"].get("strength") == "hard":
            self.issue("walking_unverified")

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


def meal_coverage(fact_snapshot: dict, schedule: list) -> list:
    return Review(fact_snapshot, schedule).meal_coverage()
