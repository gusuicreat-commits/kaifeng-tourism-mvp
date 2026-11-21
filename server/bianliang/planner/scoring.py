from collections import defaultdict
from time import monotonic

from ortools.sat.python import cp_model

from .policy import PACE_LIMIT, POLICY, ranked_key


def conjunction(cp, conditions, name):
    result = cp.new_bool_var(name)
    cp.add_bool_and(conditions).only_enforce_if(result)
    cp.add_bool_or([~condition for condition in conditions]).only_enforce_if(~result)
    return result


def first_ticket_charges(model, uses):
    cp = model.cp
    varies = len({amount for _, amount, _ in uses}) > 1
    for index, (row, amount, literal) in enumerate(uses):
        if not amount:
            continue
        blockers = []
        for other_index, (other, _, other_selected) in enumerate(uses):
            if index == other_index:
                continue
            if not varies:
                if other_index < index:
                    blockers.append(other_selected)
                continue
            day = model.object_dates[row.activity_id]
            other_day = model.object_dates[other.activity_id]
            if other_day != day:
                if other_day < day:
                    blockers.append(other_selected)
                continue
            nested = row.parent_activity_id is not None
            other_nested = other.parent_activity_id is not None
            if nested != other_nested:
                if nested:
                    blockers.append(other_selected)
                continue
            current = model.intervals[row.activity_id]
            previous = model.intervals[other.activity_id]
            current_order = 1441 * current.start - current.end
            previous_order = 1441 * previous.start - previous.end
            tie = int(other.activity_id > row.activity_id)
            before = cp.new_bool_var(f"ticket_order:{literal.index}:{other_selected.index}")
            cp.add(previous_order + tie <= current_order).only_enforce_if(before)
            cp.add(previous_order + tie > current_order).only_enforce_if(~before)
            blockers.append(conjunction(cp, [other_selected, before], f"ticket_prior:{literal.index}:{other_selected.index}"))
        charged = conjunction(cp, [literal, *[~prior for prior in blockers]], f"ticket_charge:{literal.index}") if blockers else literal
        yield amount * charged


def known_cost(model):
    """Charge the first use per ticket in windows aligned to the trip start.

    A ¥100 three-day pass used on days 3 and 4 costs ¥200 across two windows.
    Plan costing starts the validity on day 3 and charges ¥100 in total.
    This objective uses offers available on each date. After sales end on day 1,
    a ¥120 direct price on day 2 still counts even if a ¥100 pass was bought on day 1.
    Options must cover as many scheduled children as possible. A ¥150 park-and-show
    pass takes priority over ¥80 admission plus a ¥20 show. Budget exclusions and
    prepaid amounts are applied to these options before this objective is built.
    """
    rules = model.problem.cost_rules
    if rules is None:
        return sum((row.cost.amount_minor or 0) * model.intervals[row.activity_id].present
                   for row in model.problem.activities)
    cp = model.cp
    used_tickets = defaultdict(list)
    chosen = {}
    terms = [rules.fixed_minor]
    for row in sorted(model.problem.activities, key=lambda row: row.parent_activity_id is not None):
        identity = row.activity_id
        options = rules.activity_options[identity]
        present = model.intervals[identity].present
        covered = [literal for option, literal in chosen.get(row.parent_activity_id, []) if identity in option.covers]
        eligible = conjunction(cp, [present, *[~literal for literal in covered]], f"charge:{identity}") if covered else present
        counts = [sum(model.intervals[child].present for child in option.covers) for option in options]
        choices = [cp.new_bool_var(f"ticket:{identity}:{index}") for index in range(len(options))] if len(options) > 1 else [eligible]
        if len(options) > 1:
            cp.add(sum(choices) == eligible)
            for index, literal in enumerate(choices):
                for other, count in enumerate(counts):
                    if other != index:
                        cp.add(counts[index] >= count).only_enforce_if(literal)
        chosen[identity] = list(zip(options, choices))
        for option, literal in chosen[identity]:
            if option.ticket and not option.held and option.price_known:
                offset = (model.object_dates[identity] - model.problem.day.date).days
                window = offset // option.validity_days
                used_tickets[window, option.ticket].append((row, option.known_minor, literal))
            elif option.known_minor:
                terms.append(option.known_minor * literal)
    for uses in used_tickets.values():
        terms.extend(first_ticket_charges(model, uses))
    return sum(terms)


def dining_keys(dining):
    return [key for key in (("vendor", dining.vendor_id), ("dish", dining.dish_id)) if key[1] is not None]


def repeated_meals(model):
    cp = model.cp
    used = {key for dining in model.problem.occupied_dining for key in dining_keys(dining)}
    basket = defaultdict(set)
    for row in model.problem.activities:
        if row.origin == "basket" and row.dining:
            for key in dining_keys(row.dining):
                basket[key].add(model.intervals[row.activity_id].present)
    prior = defaultdict(set)
    meals = sorted(model.problem.meal_needs, key=lambda meal: (meal.date, meal.window_start, meal.need_id))
    for meal in meals:
        current = defaultdict(set)
        for row in model.problem.activities:
            if row.meal_pick is None or row.dining is None or meal.need_id not in row.satisfies_meals:
                continue
            present = model.intervals[row.activity_id].present
            keys = dining_keys(row.dining)
            blockers = set().union(*(basket[key] | prior[key] for key in keys))
            if used.intersection(keys):
                yield present
            elif blockers:
                conflict = cp.new_bool_var(f"dining_conflict:{row.activity_id}")
                cp.add_max_equality(conflict, sorted(blockers, key=lambda literal: literal.index))
                yield conjunction(cp, [present, conflict], f"repeat_meal:{row.activity_id}")
            for key in keys:
                current[key].add(present)
        for key, selected in current.items():
            prior[key].update(selected)


class Stages:
    def __init__(self, model, started):
        self.model = model
        self.cp = model.cp
        self.deadline = started + min(model.problem.budget.max_seconds, 20)
        self.base = list(model.assumptions)
        self.fixed = []
        self.ranked = []
        self.reasons = {}
        self.deferred = []
        self.best = None
        self.meals = sum(model.meal_hits.values())
        self.meal_guard = None
        self.preference_guards = []
        self.cost = (50 * (2 * sum(model.travel_minutes) + sum(model.idle_minutes) + sum(model.first_waits))
                     + 2 * sum(model.walking_cost))
        self.limit = PACE_LIMIT[model.problem.pace]

    def run(self, objective, *, extra=(), assumptions=None, hint=None, conflict_core=False):
        self.cp.clear_assumptions()
        for index in [*(self.base + self.fixed if assumptions is None else assumptions), *extra]:
            self.cp.add_assumption(self.cp.get_bool_var_from_proto_index(index) if isinstance(index, int) else index)
        self.cp.clear_hints()
        if hint is not None:
            for interval in self.model.intervals.values():
                self.cp.add_hint(interval.present, hint.value(interval.present))
                if hint.boolean_value(interval.present):
                    self.cp.add_hint(interval.start, hint.value(interval.start))
                    self.cp.add_hint(interval.end, hint.value(interval.end))
        if isinstance(objective, int) and objective == 0:
            self.cp.clear_objective()
        else:
            self.cp.minimize(objective)
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0, self.deadline - monotonic())
        solver.parameters.num_search_workers = 1 if conflict_core else self.model.problem.budget.workers
        if conflict_core:
            solver.parameters.cp_model_presolve = False
        return solver, solver.solve(self.cp)

    def fix(self, constraint, name):
        guard = self.cp.new_bool_var(name)
        self.cp.add(constraint).only_enforce_if(guard)
        self.fixed.append(guard.index)
        return guard.index

    def compare(self, interest, baseline):
        selected = self.model.selected[interest.item_id]
        present = baseline.boolean_value(selected)
        if self.limit is None and present:
            return True, baseline, None
        opposite, status = self.run(self.cost if self.limit is not None else 0,
                                    extra=[~selected if present else selected], hint=baseline)
        if status == cp_model.INFEASIBLE:
            if not present:
                self.deferred.append((interest.item_id, selected, self.fixed.copy(), self.ranked.copy()))
            return present, baseline, None
        if status != cp_model.OPTIMAL:
            return None, baseline, None
        included, excluded = (baseline, opposite) if present else (opposite, baseline)
        delta = included.value(self.cost) - excluded.value(self.cost)
        if self.limit is None or delta <= 100 * self.limit:
            return True, included, None
        hits = self.model.preference_by_item.get(interest.item_id, [])
        if hits:
            hit = self.cp.new_bool_var(f"pace_exemption:{interest.item_id}")
            self.cp.add(sum(hits) >= 1).only_enforce_if(hit)
            preferred, status = self.run(0, extra=[hit], hint=included)
            if status == cp_model.OPTIMAL:
                return True, preferred, sum(hits)
            if status != cp_model.INFEASIBLE:
                return None, baseline, None
        self.reasons[interest.item_id] = {"reason": "pace_cost_exceeded", "delta_minutes": (delta + 499) // 500 * 5}
        return False, excluded, None

    def blocked_by_stop_cap(self, selected, prior, higher, without_stop_cap):
        if len(without_stop_cap) == len(self.base):
            return False
        _, status = self.run(0, assumptions=without_stop_cap + prior, extra=[selected])
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return True
        rejected = {guard for _, guard, included in higher if not included}
        if not rejected or status != cp_model.INFEASIBLE:
            return False
        retained = [guard for guard in prior if guard not in rejected]
        _, status = self.run(0, assumptions=self.base + retained, extra=[selected])
        if status != cp_model.INFEASIBLE:
            return False
        _, status = self.run(0, assumptions=without_stop_cap + retained, extra=[selected])
        return status in (cp_model.OPTIMAL, cp_model.FEASIBLE)

    def diagnose(self):
        without_stop_cap = [index for index in self.base if self.model.assumptions[index][0] != "relaxed_stop_cap"]
        for item, selected, prior, higher in self.deferred:
            reason = self.reasons.setdefault(item, {"reason": "no_feasible_time"})
            if monotonic() >= self.deadline:
                continue
            if self.blocked_by_stop_cap(selected, prior, higher, without_stop_cap):
                reason["reason"] = "relaxed_stop_cap"
                continue
            _, status = self.run(0, assumptions=self.base, extra=[selected])
            if status == cp_model.OPTIMAL:
                prefix = self.base + self.preference_guards
                _, status = self.run(0, assumptions=prefix, extra=[selected])
                if status == cp_model.INFEASIBLE:
                    alternate, checked = self.run(-sum(self.model.timing_hits), assumptions=self.base, extra=[selected])
                    lost = [identity for identity, hits in self.model.preference_by_item.items()
                            if checked == cp_model.OPTIMAL and self.best.value(sum(hits)) > alternate.value(sum(hits))]
                    reason.update(reason="displaced_by_stated_preference", related_items=lost)
                elif status == cp_model.OPTIMAL:
                    if self.meal_guard is not None:
                        alternate, checked = self.run(-self.meals, assumptions=prefix, extra=[selected])
                        if checked != cp_model.OPTIMAL:
                            continue
                        if alternate.value(self.meals) < self.best.value(self.meals):
                            meals = [identity for identity, hit in self.model.meal_hits.items()
                                     if self.best.boolean_value(hit) and not alternate.boolean_value(hit)]
                            reason.update(reason="displaced_by_meal", related_meals=meals)
                            continue
                        prefix.append(self.meal_guard)
                    for identity, guard, included in higher:
                        prefix.append(guard)
                        _, status = self.run(0, assumptions=prefix, extra=[selected])
                        if status == cp_model.INFEASIBLE:
                            if included:
                                reason.update(reason="displaced_by_higher_rank", related_items=[identity])
                            break
                        if status != cp_model.OPTIMAL:
                            break

    def diagnose_meals(self):
        without_coverage = [index for index in self.base if self.model.assumptions[index][0] != "coverage"]
        without_must = [index for index in without_coverage if self.model.assumptions[index][0] != "must"]
        reasons = {}
        if without_must == without_coverage:
            return reasons
        for identity, hit in self.model.meal_hits.items():
            if monotonic() >= self.deadline or self.best.boolean_value(hit):
                continue
            _, status = self.run(0, assumptions=without_coverage, extra=[hit], hint=self.best)
            if status == cp_model.INFEASIBLE:
                _, relaxed = self.run(0, assumptions=without_must, extra=[hit], hint=self.best)
                if relaxed in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    reasons[identity] = "meal_displaced_by_must"
        return reasons

    def preferences_and_meals(self):
        preferred = sum(self.model.timing_hits)
        has_preferences = bool(self.model.timing_hits)
        has_meals = bool(self.model.meal_hits)
        first, status = self.run(-preferred if has_preferences else -self.meals if has_meals else self.cost)
        if status != cp_model.OPTIMAL:
            if status == cp_model.INFEASIBLE and monotonic() < self.deadline:
                diagnosis, diagnosis_status = self.run(0, conflict_core=True)
                if diagnosis_status == cp_model.INFEASIBLE:
                    first = diagnosis
            if status == cp_model.FEASIBLE:
                self.best = first
            self.first = first
            return status
        self.best = first
        if has_preferences:
            self.preference_guards.append(self.fix(preferred == self.best.value(preferred), "stated_preferences"))
        if has_meals:
            if has_preferences:
                status = self.advance(-self.meals)
                if status != cp_model.OPTIMAL:
                    return status if status == cp_model.FEASIBLE else cp_model.UNKNOWN
            self.meal_guard = self.fix(self.meals == self.best.value(self.meals), "meal_count")
        if (has_preferences or has_meals) and self.limit is not None and self.model.selected:
            return self.advance(self.cost)
        return status

    def advance(self, objective):
        solver, status = self.run(objective, hint=self.best)
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            self.best = solver
        return status

    def wants(self):
        wanted = sorted((row for row in self.model.problem.interests if row.priority == "want"),
                        key=lambda row: ranked_key(row, self.model.problem.play_eat_focus))
        unranked = []
        for interest in wanted:
            if interest.rank is None:
                unranked.append(interest)
                continue
            if not self.choose_ranked(interest):
                return False
        return self.choose_unranked(unranked)

    def choose_ranked(self, interest):
        selected = self.model.selected[interest.item_id]
        chosen, baseline, hit = self.compare(interest, self.best)
        if chosen is None:
            return False
        self.best = baseline
        guard = self.fix(selected == int(chosen), f"rank:{interest.item_id}")
        self.ranked.append((interest.item_id, guard, chosen))
        if hit is not None:
            self.cp.add(hit >= 1).only_enforce_if(self.cp.get_bool_var_from_proto_index(guard))
            return self.advance(self.cost) == cp_model.OPTIMAL
        return True

    def choose_unranked(self, interests):
        if not interests:
            return True
        count = sum(self.model.selected[row.item_id] for row in interests)
        if self.limit is not None:
            eligibility = []
            for interest in interests:
                chosen, _, hit = self.compare(interest, self.best)
                if chosen is None:
                    return False
                eligibility.append((interest, chosen, hit))
            for interest, chosen, hit in eligibility:
                if not chosen:
                    self.fix(self.model.selected[interest.item_id] == 0, f"unranked_excluded:{interest.item_id}")
                elif hit is not None:
                    self.cp.add(hit >= 1).only_enforce_if(self.model.selected[interest.item_id])
        if self.limit is None or self.meal_guard is not None:
            self.deferred.extend((row.item_id, self.model.selected[row.item_id], self.fixed.copy(), self.ranked.copy())
                                 for row in interests if row.item_id not in self.reasons)
        if self.advance(-count) != cp_model.OPTIMAL:
            return False
        self.fix(count == self.best.value(count), "unranked_count")
        return True

    def finish(self):
        if self.model.rest_hits:
            rest = sum(self.model.rest_hits)
            if self.advance(-rest) != cp_model.OPTIMAL:
                return False
            self.fix(rest == self.best.value(rest), "afternoon_rest")
        if self.model.covered_days:
            covered = sum(self.model.covered_days)
            if self.advance(-covered) != cp_model.OPTIMAL:
                return False
            self.fix(covered == self.best.value(covered), "interest_day_coverage")
        supplements = [self.model.intervals[row.activity_id].present for row in self.model.problem.activities
                       if row.kind == "meal" and row.origin == "system"]
        if supplements:
            count = sum(supplements)
            if self.advance(count) != cp_model.OPTIMAL:
                return False
            self.fix(count == self.best.value(count), "avoid_duplicate_meals")
        if self.model.repeated_meals:
            repeats = sum(self.model.repeated_meals)
            if self.advance(repeats) != cp_model.OPTIMAL:
                return False
            self.fix(repeats == self.best.value(repeats), "distinct_meals")
        route_cost = self.cost + POLICY.meal_rank_step_min * 100 * sum(
            (row.meal_pick.rank - 1) * self.model.intervals[row.activity_id].present
            for row in self.model.problem.activities if row.meal_pick)
        route_cost += POLICY.in_park_meal_penalty_min * 100 * sum(
            self.model.intervals[row.activity_id].present for row in self.model.problem.activities
            if row.is_in_park_meal())
        self.final_cost = route_cost
        if self.advance(route_cost) != cp_model.OPTIMAL:
            return False
        tie_breaks = [sum(self.model.session_delays), self.model.cost]
        if self.model.problem.cost_rules and self.model.problem.cost_rules.remaining_minor is not None:
            tie_breaks.pop()
        tie_breaks.append(sum(self.model.park_meal_arrivals))
        previous = route_cost
        for objective in tie_breaks:
            if isinstance(objective, int):
                continue
            self.fix(previous == self.best.value(previous), "route_tie")
            if self.advance(objective) != cp_model.OPTIMAL:
                return False
            previous = objective
        return True


def optimize(model, started):
    stages = Stages(model, started)
    status = stages.preferences_and_meals()
    meal_reasons = {}
    if status == cp_model.OPTIMAL:
        complete = stages.wants() and stages.finish()
        status = cp_model.OPTIMAL if complete else cp_model.FEASIBLE
        stages.deferred = [row for row in stages.deferred if not stages.best.boolean_value(row[1])]
        stages.diagnose()
        if complete:
            for item, selected in model.selected.items():
                if not stages.best.boolean_value(selected):
                    stages.reasons.setdefault(item, {"reason": "no_feasible_time"})
    if status == cp_model.UNKNOWN and stages.best is not None:
        status = cp_model.FEASIBLE
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        meal_reasons = stages.diagnose_meals()
    objective = stages.best.value(getattr(stages, "final_cost", stages.cost)) / 100 if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
    return stages.best or stages.first, status, stages.reasons, meal_reasons, objective
