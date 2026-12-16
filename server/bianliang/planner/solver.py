from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model

from .contract import Conflict, NotSelected, PlannerInput, PlannerResult, ScheduledActivity, StageResult, default_rests, is_open_endpoint
from .meals import covers_meal_window, matches_meal_need, overlapping_meals
from .park_time import per_move_minutes, reference_minutes
from .policy import ENGINE_VERSION, LEGACY_POLICY_VERSION, POLICY, POLICY_VERSION, PREVIOUS_POLICY_VERSION, STAGED_POLICY_VERSIONS, interest_score
from .capabilities import capabilities
from .policy import committed, coverage_groups, dish_sellers, eaten_elsewhere, other_meals_at, selection_bounds
from .scoring import known_cost, optimize
from .traffic import PEAK_END, PEAK_START, peak_extra


@dataclass
class Interval:
    present: cp_model.IntVar
    start: cp_model.IntVar
    end: cp_model.IntVar
    size: cp_model.IntVar
    interval: cp_model.IntervalVar


class Model:
    def __init__(self, problem: PlannerInput, *, mode_choices=None):
        self.problem = problem
        self.mode_choices = mode_choices
        self.mode_indices = {}
        self.full_transfer_cost = []
        self.cp = cp_model.CpModel()
        self.intervals: dict[str, Interval] = {}
        self.assumptions: dict[int, tuple[str, str]] = {}
        self.objective = []
        self.timing_hits = []
        self.idle_minutes = []
        self.first_waits = []
        self.meal_hits = {}
        self.meal_covers = {}
        self.travel_minutes = []
        self.park_minutes = []
        self.park_meal_arrivals = []
        self.current = problem.policy_version in STAGED_POLICY_VERSIONS
        self.selected = {}
        self.dish_sellers = dish_sellers(problem, mode_choices=mode_choices)
        self.alternative_used = {}
        self.preference_by_item = {}
        self.rest_hits = []
        self.split_rests = {}
        self.walking_cost = []
        self.transfer_cost = []
        self.cost = 0
        self.session_delays = []
        self.covered_days = []
        self.days = {day.date: day for day in problem.trip_days}
        self.object_dates = {row.activity_id: row.date or problem.day.date for row in problem.activities}
        self.object_dates.update({row.rest_id: row.date or problem.day.date for row in problem.rests})
        top_counts = [sum(row.parent_activity_id is None and self.object_dates[row.activity_id] == day
                          for row in problem.activities) for day in self.days]
        self.dense = self.current and sum(count * count for count in top_counts) >= POLICY.dense_route_pairs

    def arc_bounds(self, day, top):
        needs = {need.need_id: need for need in self.problem.meal_needs if need.date == day.date}
        exclusive = {item.item_id for item in self.problem.interests if item.priority != 'must'}
        bounds = [(day.window_start, day.window_start, set()), (day.window_end, day.window_end, set())]
        for row in top:
            first = max(day.window_start, row.earliest_start) + row.duration_min
            last = min(day.window_end, row.latest_end) - row.duration_min
            if row.fixed_end is not None:
                first, last = row.fixed_end, row.fixed_start
            if row.last_entry is not None:
                last = min(last, row.last_entry)
            keys = {('item', item) for item in row.satisfies_items if item in exclusive}
            slots = [needs[identity] for identity in row.satisfies_meals if identity in needs]
            if row.kind == 'meal' and len(slots) == 1:
                need = slots[0]
                keys.add(('meal', need.need_id))
                first = max(first, need.window_start + row.duration_min)
                last = min(last, need.window_end - row.duration_min)
            bounds.append((first, last, keys))
        return bounds

    def interval(self, identity, duration, earliest, latest, fixed_start=None, fixed_end=None, variable=False):
        cp = self.cp
        day = self.days[self.object_dates[identity]]
        present = cp.new_bool_var(f"selected:{identity}")
        start = cp.new_int_var(0, 1440, f"start:{identity}")
        end = cp.new_int_var(0, 1440, f"end:{identity}")
        size = cp.new_int_var(duration, 1440 if variable else duration, f"duration:{identity}")
        interval = cp.new_optional_interval_var(start, size, end, present, identity)
        cp.add(start >= max(earliest, day.window_start)).only_enforce_if(present)
        cp.add(end <= min(latest, day.window_end)).only_enforce_if(present)
        if fixed_start is not None:
            cp.add(start == fixed_start).only_enforce_if(present)
            cp.add(end == fixed_end).only_enforce_if(present)
        result = Interval(present, start, end, size, interval)
        self.intervals[identity] = result
        return result

    def assumption(self, kind, identity):
        literal = self.cp.new_bool_var(f"{kind}:{identity}")
        self.cp.add_assumption(literal)
        self.assumptions[literal.index] = (kind, identity)
        return literal

    def activities(self):
        cp = self.cp
        for activity in self.problem.activities:
            interval = self.interval(
                activity.activity_id, activity.duration_min, activity.earliest_start, activity.latest_end,
                activity.fixed_start, activity.fixed_end, activity.kind == "park_visit" and not activity.park_duration_fixed,
            )
            if activity.last_entry is not None:
                cp.add(interval.start <= activity.last_entry).only_enforce_if(interval.present)
            if not activity.optional:
                cp.add(interval.present == 1)
        for rest in self.problem.rests:
            interval = self.interval(rest.rest_id, rest.duration_min, rest.window_start, rest.window_end)
            if self.problem.policy_version == POLICY_VERSION and rest.optional:
                self.rest_hits.append(rest.duration_min * interval.present)
            elif self.current and rest.default:
                preferred = rest.preferred_window if self.problem.policy_version == POLICY_VERSION else None
                first, last = preferred or (720, 1020)
                self.rest_hits.append(rest.duration_min * self.window_hit(interval, first, last - rest.duration_min, rest.rest_id))
            else:
                cp.add(interval.present == 1).only_enforce_if(self.assumption("rest", rest.rest_id))
        if self.current:
            for day in self.days:
                defaults = [rest for rest in self.problem.rests if rest.default and rest.date == day]
                if len(defaults) == 1:
                    cp.add(self.intervals[defaults[0].rest_id].present == 1).only_enforce_if(self.assumption("default_rest", str(day)))
                elif defaults:
                    whole, first, second = [self.intervals[rest.rest_id] for rest in defaults]
                    cp.add(first.present == second.present)
                    cp.add(whole.present + first.present == 1).only_enforce_if(self.assumption("default_rest", str(day)))
                    cp.add(first.end < second.start).only_enforce_if(first.present, second.present)
                    self.split_rests[day] = (defaults[1].rest_id, defaults[2].rest_id)
        for interest in self.problem.interests:
            options = [self.intervals[a.activity_id].present for a in self.problem.activities
                       if interest.item_id in a.satisfies_items]
            minimum, maximum = selection_bounds(interest)
            if minimum:
                cp.add(sum(options) == 1).only_enforce_if(self.assumption("must", interest.item_id))
            else:
                cp.add(sum(options) <= maximum)
            if interest.priority == "want":
                if self.current:
                    selected = self.selected[interest.item_id] = cp.new_bool_var(f"want:{interest.item_id}")
                    covered = self.alternatives(interest, options)
                    cp.add(selected == sum(options) + (covered if covered is not None else 0))
                else:
                    self.objective.append(interest_score(interest, self.problem.play_eat_focus) * sum(options))
            if interest.timing and interest.priority != "backup":
                self.preferred_timing(interest)
        self.companions()
        for index, options in enumerate(self.problem.required_options):
            cp.add(sum(self.intervals[identity].present for identity in options) == 1).only_enforce_if(
                self.assumption("commitment", str(index)))
        self.nested_projects()
        self.meals()
        if self.current:
            self.coverage_and_free_days()

    def companions(self):
        """一站同时算几项时（在篮子里的店吃篮子里的菜，总纲第 6 节）：去了篮子里卖这道菜的店，这道菜就只在篮子里这几家店吃。"""
        for dish, sellers in sorted(self.dish_sellers.items()):
            elsewhere = [self.intervals[row.activity_id].present for row in self.problem.activities
                         if dish in row.satisfies_items and row.item_id not in sellers]
            if not elsewhere:
                continue
            for seller in sorted(sellers):
                at_seller = [self.intervals[row.activity_id].present for row in self.problem.activities
                             if seller in row.satisfies_items]
                self.cp.add(sum(elsewhere) + sum(at_seller) <= 1)

    def alternatives(self, interest, options):
        """篮子里同一道菜有几家想去的店时只去一家（总纲第 6 节，用户 2026-12-12 同意）：这家店卖的篮子里的菜，
        都已排在篮子里另一家卖它的店吃，这家可以作备选——算这项已满足，不再去。返回“用作备选”这个变量。"""
        dishes = [dish for dish, sellers in sorted(self.dish_sellers.items()) if interest.item_id in sellers]
        # 必去、已预约、付过钱的店一定去，不作备选（只预约了菜不算预约了店）。
        if (interest.priority != "want" or not dishes
                or committed(self.problem.activities, self.problem.required_options, interest.item_id, self.problem.paid_items)):
            return None
        eaten = []
        for dish in dishes:
            elsewhere = [self.intervals[row.activity_id].present
                         for row in eaten_elsewhere(self.problem.activities, self.dish_sellers[dish], dish, interest.item_id)]
            if not elsewhere:
                return None
            went = self.cp.new_bool_var(f"alternative:{interest.item_id}:{dish}")
            self.cp.add_max_equality(went, elsewhere)
            eaten.append(went)
        # 只是可以作备选：去不去这家仍由吃饭、想去各层定，第 5 节第 6 层再尽量让它作备选。
        covered = self.alternative_used[interest.item_id] = self.cp.new_bool_var(f"alternative:{interest.item_id}")
        for went in eaten:
            self.cp.add_implication(covered, went)
        meals = [self.intervals[row.activity_id].present for row in other_meals_at(self.problem.activities, interest.item_id)]
        self.cp.add(sum(options) + sum(meals) == 0).only_enforce_if(covered)
        return covered

    def coverage_and_free_days(self):
        interests = {row.item_id: row for row in self.problem.interests if row.priority != "backup"}
        eligible = [activity for activity in self.problem.activities if activity.origin == "basket"
                    and interests.keys() & set(activity.satisfies_items)]
        for group, items in coverage_groups(self.problem):
            present = [self.intervals[row.activity_id].present for row in eligible if items.intersection(row.satisfies_items)]
            self.cp.add(sum(present) >= 1).only_enforce_if(self.assumption('coverage', group))
        for day in self.problem.free_days:
            free = self.assumption("free_day", str(day))
            present = [self.intervals[row.activity_id].present for row in eligible if self.object_dates[row.activity_id] == day]
            self.cp.add(sum(present) == 0).only_enforce_if(free)
            self.timing_hits.append(free)

    def window_hit(self, interval, first, last, identity):
        hit = self.cp.new_bool_var(f"timing:{identity}")
        self.cp.add_implication(hit, interval.present)
        self.cp.add(interval.start >= first).only_enforce_if(hit)
        self.cp.add(interval.start <= last).only_enforce_if(hit)
        return hit

    def preferred_timing(self, interest):
        timing = interest.timing
        for activity in self.problem.activities:
            if interest.item_id not in activity.satisfies_items:
                continue
            interval = self.intervals[activity.activity_id]
            if timing.date == self.object_dates[activity.activity_id]:
                self.timing_hits.append(interval.present)
                self.preference_by_item.setdefault(interest.item_id, []).append(interval.present)
            if timing.start is not None:
                last_start = timing.start if timing.end is None else timing.end - 1
                hit = self.window_hit(interval, timing.start, last_start, f"{interest.item_id}:{activity.activity_id}")
                self.timing_hits.append(hit)
                self.preference_by_item.setdefault(interest.item_id, []).append(hit)

    def nested_projects(self):
        cp = self.cp
        for park in (a for a in self.problem.activities if a.kind == "park_visit"):
            parent = self.intervals[park.activity_id]
            children = [a for a in self.problem.activities if a.parent_activity_id == park.activity_id]
            if park.entry_only:
                cp.add(parent.present == sum(self.intervals[a.activity_id].present for a in children))
            if not children:
                cp.add(parent.size == max(park.park_empty_min or 0, park.duration_min))
                continue
            starts, ends, presences, durations = [], [], [], []
            for child in children:
                interval = self.intervals[child.activity_id]
                cp.add_implication(interval.present, parent.present)
                cp.add(parent.start <= interval.start).only_enforce_if(interval.present)
                cp.add(interval.end <= parent.end).only_enforce_if(interval.present)
                if child.admission_deadline is not None:
                    cp.add(parent.start <= child.admission_deadline).only_enforce_if(interval.present)
                if park.park_duration_fixed:
                    continue
                first = cp.new_int_var(0, 1440, f"first:{child.activity_id}")
                last = cp.new_int_var(0, 1440, f"last:{child.activity_id}")
                cp.add(first == interval.start).only_enforce_if(interval.present)
                cp.add(first == 1440).only_enforce_if(~interval.present)
                cp.add(last == interval.end).only_enforce_if(interval.present)
                cp.add(last == 0).only_enforce_if(~interval.present)
                starts.append(first)
                ends.append(last)
                presences.append(interval.present)
                durations.append(child.duration_min * interval.present)
            for index, left in enumerate(children):
                for right in children[index + 1:]:
                    self.separate_park_projects(left, right)
            if park.park_duration_fixed:
                continue
            first = cp.new_int_var(0, 1440, f"first_session:{park.activity_id}")
            last = cp.new_int_var(0, 1440, f"last_session:{park.activity_id}")
            any_child = cp.new_bool_var(f"has_children:{park.activity_id}")
            span = cp.new_int_var(0, 1440, f"session_span:{park.activity_id}")
            cp.add_min_equality(first, starts)
            cp.add_max_equality(last, ends)
            cp.add_max_equality(any_child, presences)
            project_presences = [present for child, present in zip(children, presences) if not child.is_in_park_meal()]
            any_project = any_child
            if len(project_presences) != len(presences):
                any_project = cp.new_bool_var(f"has_projects:{park.activity_id}")
                cp.add_max_equality(any_project, project_presences or [0])
            base = park.park_base_min or POLICY.entry_overhead_min
            cp.add(span == last - first + base).only_enforce_if(any_project)
            cp.add(span == 0).only_enforce_if(~any_project)
            entry_wait = cp.new_int_var(0, 1440, f"entry_wait:{park.activity_id}")
            deadlines = [0]
            if park.last_entry is not None:
                deadlines.append(last - park.last_entry)
            for child in children:
                if child.admission_deadline is not None:
                    wait = cp.new_int_var(-1440, 1440, f"admission_wait:{child.activity_id}")
                    selected = self.intervals[child.activity_id].present
                    cp.add(wait == last - child.admission_deadline).only_enforce_if(selected)
                    cp.add(wait == 0).only_enforce_if(~selected)
                    deadlines.append(wait)
            cp.add_max_equality(entry_wait, deadlines)
            if park.park_base_min is not None or any_project is not any_child:
                cp.add(parent.size == max(park.park_empty_min or 0, park.duration_min)).only_enforce_if(~any_project)
                minimum = cp.new_int_var(0, 1440, f"park_duration:{park.activity_id}")
                cp.add_max_equality(minimum, [park.duration_min, span, entry_wait])
                if self.current and park.park_base_min is not None and any_project is not any_child:
                    meal_presences = [present for child, present in zip(children, presences) if child.is_in_park_meal()]
                    has_meal = cp.new_bool_var(f"has_park_meal:{park.activity_id}")
                    cp.add_max_equality(has_meal, meal_presences)
                    cp.add(parent.size >= minimum).only_enforce_if(any_project)
                    cp.add(parent.size == minimum).only_enforce_if([any_project, ~has_meal])
                    arrival = cp.new_int_var(0, 1440, f"park_meal_arrival:{park.activity_id}")
                    cp.add(arrival == parent.start).only_enforce_if([any_project, has_meal])
                    cp.add(arrival == 0).only_enforce_if(~any_project)
                    cp.add(arrival == 0).only_enforce_if(~has_meal)
                    self.park_meal_arrivals.append(arrival)
                else:
                    cp.add(parent.size == minimum).only_enforce_if(any_project)
            else:
                cp.add_max_equality(parent.size, [park.duration_min, span, entry_wait])
            if park.park_base_min is not None:
                occupied = cp.new_int_var(0, 1440, f"park_minutes:{park.activity_id}")
                cp.add(occupied == parent.size).only_enforce_if(parent.present)
                cp.add(occupied == 0).only_enforce_if(~parent.present)
                self.park_minutes.append(occupied)
            reference = reference_minutes(base, park.park_empty_min)
            # Moves occur only between consecutive present children, so n children need n - 1 moves.
            transition = per_move_minutes() * (sum(presences) - any_child)
            covered = cp.new_int_var(0, 1440, f"park_covered:{park.activity_id}")
            cp.add_min_equality(covered, [parent.size, reference + sum(durations) + transition])
            idle = cp.new_int_var(0, 1440, f"park_idle:{park.activity_id}")
            cp.add(idle == parent.size - covered).only_enforce_if(any_project)
            cp.add(idle == 0).only_enforce_if(~any_project)
            self.idle_minutes.append(idle)

    def separate_park_projects(self, left, right):
        first, second = self.intervals[left.activity_id], self.intervals[right.activity_id]
        gap = POLICY.in_park_transition_min
        if left.fixed_start is not None and right.fixed_start is not None:
            earlier, later = sorted((left, right), key=lambda activity: activity.fixed_start)
            if later.fixed_start < earlier.fixed_end + gap:
                self.cp.add(first.present + second.present <= 1)
            return
        order = self.cp.new_bool_var(f"park_order:{left.activity_id}:{right.activity_id}")
        self.cp.add(first.end + gap <= second.start).only_enforce_if(first.present, second.present, order)
        self.cp.add(second.end + gap <= first.start).only_enforce_if(first.present, second.present, ~order)

    def meal_eligibility(self, meal, activity):
        interval = self.intervals[activity.activity_id]
        checks = [interval.present]
        expressions = covers_meal_window(meal, interval.start, interval.end, duration=interval.size)
        inverses = covers_meal_window(meal, interval.start, interval.end, duration=interval.size, inverse=True)
        for expression, inverse, name in zip(expressions, inverses, ("after", "before", "stay")):
            check = self.cp.new_bool_var(f"meal:{meal.need_id}:{activity.activity_id}:{name}")
            self.cp.add(expression).only_enforce_if(check)
            self.cp.add(inverse).only_enforce_if(~check)
            checks.append(check)
        eligible = self.cp.new_bool_var(f"covers:{meal.need_id}:{activity.activity_id}")
        self.cp.add_bool_and(checks).only_enforce_if(eligible)
        self.cp.add_bool_or([~check for check in checks]).only_enforce_if(~eligible)
        return eligible

    def meals(self):
        cp = self.cp
        overlaps = [{first.need_id, second.need_id} for first, second, minutes in overlapping_meals(self.problem.meal_needs)
                    if minutes >= max(first.stay_min, second.stay_min)]
        eligible_by_activity = {row.activity_id: [] for row in self.problem.activities
                                if any(pair.issubset(row.satisfies_meals) for pair in overlaps)}
        for meal in self.problem.meal_needs:
            basket, system = [], []
            for activity in self.problem.activities:
                if not matches_meal_need(meal, self.object_dates[activity.activity_id], activity.satisfies_meals):
                    continue
                eligible = self.meal_eligibility(meal, activity)
                cover = eligible
                if activity.activity_id in eligible_by_activity:
                    eligible_by_activity[activity.activity_id].append(eligible)
                    cover = cp.new_bool_var(f"assigned:{meal.need_id}:{activity.activity_id}")
                    cp.add(cover <= eligible)
                (system if activity.kind == "meal" else basket).append(cover)
                self.meal_covers.setdefault(activity.activity_id, {})[meal.need_id] = cover
            # meal_satisfied allows multiple basket covers or one system cover on its own.
            if self.current:
                covered = cp.new_bool_var(f"meal_covered:{meal.need_id}")
                cp.add_max_equality(covered, basket + system or [0])
                self.meal_hits[meal.need_id] = covered
                if meal.required:
                    cp.add(covered == 1).only_enforce_if(self.assumption("meal", meal.need_id))
                cp.add(sum(system) <= 1)
                for cover in basket:
                    cp.add(sum(system) == 0).only_enforce_if(cover)
            else:
                # The earlier policies require exactly one cover from either source.
                cp.add(sum(basket + system) == 1).only_enforce_if(self.assumption("meal", meal.need_id))
        for activity in self.problem.activities:
            if eligible_slots := eligible_by_activity.get(activity.activity_id):
                assigned = list(self.meal_covers[activity.activity_id].values())
                cp.add_at_most_one(assigned)
                for eligible in eligible_slots:
                    cp.add_bool_or(assigned).only_enforce_if(eligible)
            if activity.kind == "meal":
                cp.add(self.intervals[activity.activity_id].present <= sum(self.meal_covers.get(activity.activity_id, {}).values()))

    def interest_days(self):
        if len(self.days) == 1 or self.problem.policy_version == LEGACY_POLICY_VERSION:
            return []
        interests = {interest.item_id for interest in self.problem.interests if interest.priority != "backup"}
        options_by_date = {day: [] for day in self.days}
        for activity in self.problem.activities:
            if interests.intersection(activity.satisfies_items):
                identity = activity.activity_id
                options_by_date[self.object_dates[identity]].append(self.intervals[identity].present)
        covered_days = []
        for day, options in options_by_date.items():
            if options and day not in self.problem.free_days:
                covered = self.cp.new_bool_var(f"has_interest:{day}")
                self.cp.add_max_equality(covered, options)
                covered_days.append(covered)
        return covered_days

    def route(self):
        for day in self.problem.trip_days:
            self.day_route(day)
        if self.current:
            self.covered_days = self.interest_days()
            for activity in self.problem.activities:
                present = self.intervals[activity.activity_id].present
                if "session_window_hit" in activity.policy_penalties:
                    self.timing_hits.append(present)
                    for item in activity.satisfies_items:
                        self.preference_by_item.setdefault(item, []).append(present)
                if activity.kind == "session":
                    day_offset = (self.object_dates[activity.activity_id] - self.problem.day.date).days * 1440
                    self.session_delays.append((day_offset + activity.fixed_start) * present)
            self.cost = known_cost(self) + sum(self.transfer_cost)
            if self.problem.cost_rules and self.problem.cost_rules.remaining_minor is not None:
                self.cp.add(self.cost <= self.problem.cost_rules.remaining_minor).only_enforce_if(
                    self.assumption("budget", "known_cost"))
            return
        session_delays, delay_limits = [], {}
        interests = {interest.item_id for interest in self.problem.interests}
        for activity in self.problem.activities:
            present = self.intervals[activity.activity_id].present
            if "session_window_miss" in activity.policy_penalties:
                self.objective.append(-POLICY.session_window_miss_penalty * present)
            if activity.kind == "session":
                day = self.days[self.object_dates[activity.activity_id]]
                delay = POLICY.session_start_tiebreak * max(0, activity.fixed_start - day.window_start)
                session_delays.append(delay * present)
                group = next((item for item in activity.satisfies_items if item in interests), None)
                key = ("interest", group) if group else ("activity", activity.activity_id)
                delay_limits[key] = max(delay_limits.get(key, 0), delay)
        window_minutes = sum(day.window_end - day.window_start for day in self.problem.trip_days)
        park_limit = window_minutes if self.park_minutes else 0
        tie_scale = 1 + park_limit + sum(delay_limits.values())
        minute_cost_limit = max(POLICY.idle_minute_penalty, POLICY.travel_minute_penalty) * window_minutes
        covered_days = self.interest_days()
        empty_day_cost = POLICY.empty_interest_day_weight * (minute_cost_limit + 1)
        empty_day_penalty = empty_day_cost * (len(covered_days) - sum(covered_days))
        primary_scale = 1 + minute_cost_limit + empty_day_cost * len(covered_days)
        primary_score = sum(self.objective)
        if self.timing_hits:
            primary_score = (1 + 2 * len(self.problem.interests)) * primary_score + sum(self.timing_hits)
        idle_penalty = POLICY.idle_minute_penalty * sum(self.idle_minutes)
        travel_penalty = POLICY.travel_minute_penalty * sum(self.travel_minutes)
        self.cp.maximize(tie_scale * (primary_scale * primary_score - empty_day_penalty - idle_penalty - travel_penalty)
                         - sum(self.park_minutes) - sum(session_delays))

    def day_route(self, day):
        cp = self.cp
        top = [a for a in self.problem.activities if a.parent_activity_id is None
               and self.object_dates[a.activity_id] == day.date]
        locations = [day.start.loc_id, day.end.loc_id] + [a.loc_id for a in top]
        intervals = [None, None] + [self.intervals[a.activity_id] for a in top]
        day_rests = [rest for rest in self.problem.rests if self.object_dates[rest.rest_id] == day.date]
        cp.add_no_overlap([interval.interval for interval in intervals[2:]]
                          + [self.intervals[rest.rest_id].interval for rest in day_rests])
        scoped_transfers = [t for t in self.problem.transfers if (t.date or self.problem.day.date) == day.date]
        transfers = {(t.from_loc, t.to_loc): t.minutes for t in scoped_transfers}
        extras = {(t.from_loc, t.to_loc): t.peak_extra_min for t in scoped_transfers if t.peak_extra_min}
        walking = {(t.from_loc, t.to_loc): t.walking_m or 0 for t in scoped_transfers}
        prices = {(t.from_loc, t.to_loc): t.known_cost_minor for t in scoped_transfers}
        full_prices = dict(prices)
        day_choices = (self.mode_choices or {}).get(day.date, {})
        walk_bound = max(walking.values(), default=0)
        price_bound = max(prices.values(), default=0)
        full_bound = 0
        for pair, options in day_choices.items():
            # A route quote supplies its time, walking distance and fare together.
            index = cp.new_int_var(0, len(options) - 1, f"mode:{day.date}:{pair}")
            self.mode_indices[day.date, pair] = index
            peaks = tuple(option.get("peak_extra_min", 0) for option in options)
            extras[pair] = peaks if min(peaks) != max(peaks) else peaks[0]
            for table, field in ((transfers, "minutes"), (walking, "walking_m"), (prices, "known_cost_minor"),
                                 (full_prices, "full_price_minor")):
                values = [option[field] or 0 for option in options]
                if field == "walking_m":
                    walk_bound = max(walk_bound, *values)
                if field == "known_cost_minor":
                    price_bound = max(price_bound, *values)
                if field == "full_price_minor":
                    full_bound = max(full_bound, *values)
                if min(values) == max(values):
                    table[pair] = values[0]
                else:
                    selected = cp.new_int_var(min(values), max(values), field)
                    cp.add_element(index, values, selected)
                    table[pair] = selected
        walking_known = all(t.walking_m is not None for t in scoped_transfers)
        hard_walking = self.current and self.problem.walking_hard and self.problem.walking_limit_m is not None
        prefer_walking = walking_known and day.date in self.problem.reduce_walking_dates
        distances = []
        arcs = [(1, 0, cp.new_constant(1))]
        last_end = cp.new_int_var(day.window_start, day.window_end, f"last_end:{day.date}")
        if self.current:
            first_wait = cp.new_int_var(0, day.window_end - day.window_start, f"first_wait:{day.date}")
            self.first_waits.append(first_wait)
        occupied, inbound_travel = [], []
        bounds = self.arc_bounds(day, top) if self.dense else None
        for index in range(2, len(intervals)):
            interval = intervals[index]
            arcs.append((index, index, ~interval.present))
            used = cp.new_int_var(0, day.window_end - day.window_start, f"occupied:{day.date}:{index}")
            cp.add(used == interval.size).only_enforce_if(interval.present)
            cp.add(used == 0).only_enforce_if(~interval.present)
            occupied.append(used)
        departures = {}
        rest_at_start = None
        if day_rests:
            # 休息接在实际停靠点之后。有固定出发地点时也可以在那里休息（总纲第 10 节）。
            attached = {rest.rest_id: [] for rest in day_rests}
            rest_stops = list(range(2, len(intervals)))
            if not is_open_endpoint(day.start.loc_id):
                rest_stops.insert(0, 0)
            for index in rest_stops:
                node_end = day.window_start if index == 0 else intervals[index].end
                ends = [node_end]
                for rest in day_rests:
                    interval = self.intervals[rest.rest_id]
                    after = cp.new_bool_var(f"rest_after:{rest.rest_id}:{index}")
                    attached[rest.rest_id].append((index, after))
                    if index:
                        cp.add_implication(after, intervals[index].present)
                    cp.add(interval.start >= node_end).only_enforce_if(after)
                    rest_end = cp.new_int_var(0, 1440, f"rest_end:{rest.rest_id}:{index}")
                    cp.add(rest_end == interval.end).only_enforce_if(after)
                    cp.add(rest_end == 0).only_enforce_if(~after)
                    ends.append(rest_end)
                departure = cp.new_int_var(0, 1440, f"departure:{day.date}:{index}")
                cp.add_max_equality(departure, ends)
                departures[index] = departure
            if day.date in self.split_rests:
                # 轻松默认休息拆成两段时，两段分别接在不同的站之后；同一站连着歇就是一整段（总纲第 2 节）。
                first, second = self.split_rests[day.date]
                for (_, first_after), (_, second_after) in zip(attached[first], attached[second]):
                    cp.add(first_after + second_after <= 1)
            for rest in day_rests:
                interval = self.intervals[rest.rest_id]
                cp.add(sum(after for _, after in attached[rest.rest_id]) == interval.present)
                used = cp.new_int_var(0, day.window_end - day.window_start, f"occupied:{rest.rest_id}")
                cp.add(used == interval.size).only_enforce_if(interval.present)
                cp.add(used == 0).only_enforce_if(~interval.present)
                occupied.append(used)
            if self.current and 0 in departures:
                at_start = [after for rest in day_rests for index, after in attached[rest.rest_id] if index == 0]
                rest_at_start = cp.new_bool_var(f"rest_at_start:{day.date}")
                cp.add_max_equality(rest_at_start, at_start)
                starts = []
                for rest in day_rests:
                    after = next(after for index, after in attached[rest.rest_id] if index == 0)
                    start = cp.new_int_var(0, 1440, f"first_rest_start:{rest.rest_id}")
                    cp.add(start == self.intervals[rest.rest_id].start).only_enforce_if(after)
                    cp.add(start == 1440).only_enforce_if(~after)
                    starts.append(start)
                earliest = cp.new_int_var(0, 1440, f"first_rest:{day.date}")
                cp.add_min_equality(earliest, starts)
                cp.add(first_wait == earliest - day.window_start).only_enforce_if(rest_at_start)
        peak_bounds = bounds or (self.arc_bounds(day, top) if extras else None)
        rest_end_limit = max((rest.window_end for rest in day_rests), default=0)
        for source in [0, *range(2, len(intervals))]:
            source_end = departures.get(source, day.window_start if source == 0 else intervals[source].end)
            latest_end = day.window_start if not source else top[source - 2].fixed_end or top[source - 2].latest_end
            if source in departures:
                latest_end = max(latest_end, rest_end_limit)
            can_peak = peak_bounds and peak_bounds[source][0] < PEAK_END and latest_end >= PEAK_START
            peak_cache = {}
            for target in [1, *range(2, len(intervals))]:
                if source == target:
                    continue
                if bounds and (bounds[source][2] & bounds[target][2] or bounds[source][0] > bounds[target][1]):
                    continue
                travel = self.arc_travel(source, target, locations, transfers)
                if travel is None:
                    continue
                if bounds and isinstance(travel, int) and bounds[source][0] + travel > bounds[target][1]:
                    continue
                arc = cp.new_bool_var(f"arc:{source}:{target}")
                arcs.append((source, target, arc))
                target_start = day.window_end if target == 1 else intervals[target].start
                arrival = source_end + travel
                if can_peak and locations[source] != locations[target]:
                    pair = locations[source], locations[target]
                    maximum = extras.get(pair, 0)
                    shortest = travel if isinstance(travel, int) else min(o["minutes"] for o in day_choices[pair])
                    if maximum and peak_bounds[target][1] >= PEAK_START + shortest:
                        departure = source_end
                        if peak_bounds[source][0] == latest_end:
                            departure = latest_end
                        arrival += self._peak_extra(departure, maximum, day.date, pair, peak_cache)
                cp.add(target_start >= arrival).only_enforce_if(arc)
                if self.current and source == 0:
                    condition = [arc] if rest_at_start is None else [arc, ~rest_at_start]
                    cp.add(first_wait == (0 if target == 1 else target_start - arrival)).only_enforce_if(condition)
                cost = self.arc_value(arc, travel, day.window_end - day.window_start)
                self.travel_minutes.append(cost)
                if target == 1:
                    cp.add(last_end == source_end).only_enforce_if(arc)
                else:
                    inbound_travel.append(cost)
                if hard_walking or prefer_walking:
                    distance = self.arc_travel(source, target, locations, walking)
                    distances.append(self.arc_value(arc, distance, walk_bound))
                if self.current and price_bound:
                    price = self.arc_travel(source, target, locations, prices)
                    self.transfer_cost.append(self.arc_value(arc, price, price_bound))
                if full_bound and self.problem.cost_rules and self.problem.cost_rules.remaining_minor is not None:
                    full_price = self.arc_travel(source, target, locations, full_prices)
                    self.full_transfer_cost.append(self.arc_value(arc, full_price, full_bound))
        cp.add_circuit(arcs)
        idle = cp.new_int_var(0, day.window_end - day.window_start, f"idle:{day.date}")
        cp.add(idle == last_end - day.window_start - sum(occupied) - sum(inbound_travel))
        self.idle_minutes.append(idle)
        if self.current:
            if hard_walking or prefer_walking:
                total = sum(distances)
                limit = self.problem.walking_limit_m
                if hard_walking:
                    cp.add(total <= limit).only_enforce_if(self.assumption("walking_limit", str(day.date)))
                if prefer_walking:
                    self.walking_cost.append(total)
                    if limit is not None and not self.problem.walking_hard:
                        excess = cp.new_int_var(0, max(walking.values(), default=0) * len(locations), f"walking_excess:{day.date}")
                        cp.add_max_equality(excess, [0, total - limit])
                        self.walking_cost.append(excess)
            if self.problem.pace == "relaxed":
                stops = [self.intervals[row.activity_id].present for row in top
                         if not (row.origin == "system" and row.kind == "meal")]
                cp.add(sum(stops) <= 4).only_enforce_if(self.assumption("relaxed_stop_cap", str(day.date)))
            return
        self.objective.append(-POLICY.walking_meter_penalty * sum(distances))
        for activity in top:
            score = -POLICY.station_penalty
            if self.problem.pace == "relaxed":
                score -= POLICY.relaxed_station_penalty
            elif self.problem.pace == "more":
                score += POLICY.more_station_reward
            # System additions meet authorizations; pace cannot reward an extra, unnecessary meal.
            if activity.origin == "system":
                score = -POLICY.system_station_penalty
            self.objective.append(score * self.intervals[activity.activity_id].present)

    def _peak_extra(self, departure, maximum, date, pair, cache):
        # 同一个出发点共享高峰剩余分钟；多条弧的 E 一样时也共享 min(E, 剩余分钟)。
        cp = self.cp
        if isinstance(maximum, tuple):
            key = pair
            if key in cache:
                return cache[key]
            values = [min(value, PEAK_END - PEAK_START) for value in maximum]
            if isinstance(departure, int):
                values = [peak_extra(value, departure) for value in values]
            maximum = cp.new_int_var(min(values), max(values), "mode_peak")
            cp.add_element(self.mode_indices[date, pair], values, maximum)
            if isinstance(departure, int):
                cache[key] = maximum
                return maximum
        else:
            if isinstance(departure, int):
                return peak_extra(maximum, departure)
            key = maximum = min(maximum, PEAK_END - PEAK_START)
            if key in cache:
                return cache[key]
        if "room" not in cache:
            started = cp.new_bool_var("peak_started")
            cp.add(departure >= PEAK_START).only_enforce_if(started)
            cp.add(departure < PEAK_START).only_enforce_if(~started)
            room = cp.new_int_var(0, PEAK_END - PEAK_START, "peak_room")
            cp.add(room == 0).only_enforce_if(~started)
            cp.add_max_equality(room, [0, PEAK_END - departure]).only_enforce_if(started)
            cache["room"] = room
        extra = cp.new_int_var(0, PEAK_END - PEAK_START, "peak_extra")
        cp.add_min_equality(extra, [maximum, cache["room"]])
        cache[key] = extra
        return extra

    def arc_value(self, arc, value, upper):
        if isinstance(value, int):
            return value * arc
        result = self.cp.new_int_var(0, upper, f"arc_value:{arc.index}:{value.index}")
        self.cp.add(result == value).only_enforce_if(arc)
        self.cp.add(result == 0).only_enforce_if(~arc)
        return result

    @staticmethod
    def arc_travel(source, target, locations, transfers):
        if locations[source] == locations[target]:
            return 0
        return transfers.get((locations[source], locations[target]))

    def conflict(self, solver):
        core = [self.assumptions[index] for index in solver.sufficient_assumptions_for_infeasibility()
                if index in self.assumptions]
        items = [identity for kind, identity in core if kind == "must"]
        meals = {identity for kind, identity in core if kind == "meal"}
        involved = [a.activity_id for a in self.problem.activities
                    if set(a.satisfies_items) & set(items) or set(a.satisfies_meals) & meals]
        involved.extend(identity for kind, identity in core if kind == "rest")
        independent_minima = {}
        for item in items:
            options = [a for a in self.problem.activities if item in a.satisfies_items]
            if options and all(a.parent_activity_id is None and len(a.satisfies_items) == 1 for a in options):
                independent_minima[item] = min(a.duration_min for a in options)
        return Conflict(
            involved_activity_ids=involved, involved_items=items,
            constraints=[f"{kind}:{identity}" for kind, identity in core],
            explanation_facts={
                "scope": "本次条件与候选范围", "core_is_minimal": False,
                "must_min_duration_sum": sum(independent_minima.values()),
                "independent_min_durations": independent_minima,
                "available_window_min": sum(day.window_end - day.window_start for day in self.problem.trip_days),
                "joint_days": len(self.problem.trip_days), "all_day_assignments": True,
                "nested_sessions_not_added": True,
                "diagnosis": "sufficient_assumption_core" if core else "combination_infeasible_cause_undiagnosed",
            },
        )


def build_model(problem, *, mode_choices=None):
    if problem.policy_version in STAGED_POLICY_VERSIONS and problem.pace == "relaxed" and problem.default_rest:
        rests = [rest for day in problem.trip_days if not any((row.date or problem.day.date) == day.date for row in problem.rests)
                 and not (day.date in problem.free_days and is_open_endpoint(day.start.loc_id))
                 for rest in default_rests(day)]
        problem = problem.model_copy(update={"rests": [*problem.rests, *rests]})
    model = Model(problem, mode_choices=mode_choices)
    model.activities()
    model.route()
    return model


def read_schedule(model, solver):
    return sorted([
        ScheduledActivity(activity_id=identity, date=model.object_dates[identity],
                          start=solver.value(interval.start), end=solver.value(interval.end),
                          meal_need_id=next((slot for slot, assigned in model.meal_covers.get(identity, {}).items()
                                             if solver.boolean_value(assigned)), None))
        for identity, interval in model.intervals.items() if solver.boolean_value(interval.present)
    ], key=lambda row: (row.date, row.start, -row.end, row.activity_id))


def meal_solution(problem, primary, *, budget_seconds):
    limited = problem.model_copy(update={"budget": problem.budget.model_copy(update={"max_seconds": budget_seconds})})
    return _solve(limited, primary.schedule)


def satisfied_items(model, present):
    """一份行程（活动编号集合）满足了哪些兴趣：排进去的，加上用作备选的店（总纲第 6 节 VA1）。另算省钱、节奏时按它固定兴趣。"""
    items = {item for row in model.problem.activities if row.activity_id in present for item in row.satisfies_items}
    return items | {item for item in model.alternative_used if item not in items
                    and not any(row.activity_id in present for row in other_meals_at(model.problem.activities, item)) and all(
        any(row.activity_id in present for row in eaten_elsewhere(model.problem.activities, sellers, dish, item))
        for dish, sellers in model.dish_sellers.items() if item in sellers)}


def keep_alternatives(model, present):
    """沿用主方案的去处时，哪家店是备选也照主方案固定，不让两家互换（总纲第 6 节 VA1）。"""
    satisfied = satisfied_items(model, present)
    visited = {item for row in model.problem.activities if row.activity_id in present for item in row.satisfies_items}
    for item, covered in model.alternative_used.items():
        model.cp.add(covered == int(item in satisfied and item not in visited))


def keep_destinations(model, schedule):
    present = {row.activity_id for row in schedule}
    chosen_items = satisfied_items(model, present)
    keep_alternatives(model, present)
    for item, selected in model.selected.items():
        model.cp.add(selected == int(item in chosen_items))
    visits = {}
    for row in model.problem.activities:
        if row.kind in ('visit', 'park_visit', 'session'):
            key = (row.kind, row.item_id, row.loc_id if row.kind != 'session' else None)
            visits.setdefault(key, []).append(row.activity_id)
    for options in visits.values():
        model.cp.add(sum(model.intervals[identity].present for identity in options) == len(present.intersection(options)))


def solve(problem: PlannerInput) -> PlannerResult:
    return _solve(problem)


def _solve(problem, fixed_destinations=None):
    started = monotonic()
    current = problem.policy_version in STAGED_POLICY_VERSIONS
    metadata = dict(input_snapshot_id=problem.input_snapshot_id, engine_version=ENGINE_VERSION if current else "cpsat-s18-1",
                    policy_version=problem.policy_version)
    if not current and problem.policy_version not in (PREVIOUS_POLICY_VERSION, LEGACY_POLICY_VERSION):
        return PlannerResult(**metadata, status="unsupported", stop_reason="policy_version", solve_seconds=0)
    model = build_model(problem)
    if fixed_destinations is not None:
        keep_destinations(model, fixed_destinations)
    reasons, meal_reasons = {}, {}
    if current:
        solver, status, reasons, meal_reasons, objective, metadata['stage_report'] = optimize(
            model, started, meal_first=fixed_destinations is not None)
    else:
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = problem.budget.max_seconds
        solver.parameters.num_search_workers = problem.budget.workers
        search_started = monotonic()
        status = solver.solve(model.cp)
        objective = solver.value(sum(model.objective)) if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
        metadata['stage_report'] = [StageResult(
            name='legacy_objective', seconds=monotonic() - search_started, budget_seconds=problem.budget.max_seconds,
            status='optimal' if status == cp_model.OPTIMAL else 'feasible' if status == cp_model.FEASIBLE else 'skipped',
            value=round(solver.objective_value) if objective is not None else None)]
    elapsed = monotonic() - started
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        schedule = read_schedule(model, solver)
        return PlannerResult(
            **metadata, status="feasible", stop_reason="optimal" if status == cp_model.OPTIMAL else "time_limit_feasible",
            solve_seconds=elapsed, objective=objective, schedule=schedule, interest_reasons=reasons,
            meal_reasons=meal_reasons,
            not_selected=[NotSelected(activity_id=identity, reason="not_selected_in_this_solution")
                          for identity, interval in model.intervals.items() if not solver.boolean_value(interval.present)],
        )
    if status == cp_model.INFEASIBLE:
        return PlannerResult(**metadata, status="proven_conflict", stop_reason="infeasible", solve_seconds=elapsed,
                             conflict=model.conflict(solver))
    return PlannerResult(**metadata, status="invalid_input" if status == cp_model.MODEL_INVALID else "not_found_yet",
                         stop_reason="model_invalid" if status == cp_model.MODEL_INVALID else "time_limit_no_solution",
                         solve_seconds=elapsed)


solve.capabilities = capabilities
