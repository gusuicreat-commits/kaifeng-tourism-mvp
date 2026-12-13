from collections import defaultdict
from time import monotonic

from ortools.sat.python import cp_model
from ortools.sat.python.cp_model_helper import ResponseHelper

from .contract import StageResult
from .meals import daily_vendor_groups, heavy_meal_terms, light_meal_terms
from .day_patterns import PatternLimit
from .pattern_scoring import pattern_solution
from .policy import PACE_LIMIT, POLICY, pace_exclusion, rank_displacement, ranked_key

SOLUTIONS = (cp_model.OPTIMAL, cp_model.FEASIBLE)


def conjunction(cp, conditions, name):
    result = cp.new_bool_var(name)
    cp.add_bool_and(conditions).only_enforce_if(result)
    cp.add_bool_or([~condition for condition in conditions]).only_enforce_if(~result)
    return result


# 第 12 层路程之后的打平层，按顺序（总纲第 5 节第 13–16 层）。
TIE_STAGES = ('session_delays', 'known_cost', 'park_meal_arrivals', 'rest_pieces')

class SavedAssignment:
    def __init__(self, response):
        self.response_proto = response

    def value(self, expression):
        return ResponseHelper.value(self.response_proto, expression)

    def boolean_value(self, literal):
        return ResponseHelper.boolean_value(self.response_proto, literal)


class RepeatWitness(cp_model.CpSolverSolutionCallback):
    """Keep one complete schedule already visited during the pace search."""

    def __init__(self, stages):
        super().__init__()
        self.stages = stages
        self.prefix = None
        self.scores = None
        self.assignment = None

    def on_solution_callback(self):
        prefix = self.stages.fixed_outcomes(self)
        scores = self.stages.repeat_values(self)
        if prefix != self.prefix or scores < self.scores:
            self.prefix = prefix
            self.scores = scores
            self.assignment = SavedAssignment(self.response_proto)


def first_ticket_charges(model, uses):
    cp = model.cp
    days = defaultdict(list)
    for row, option, literal in uses:
        days[model.object_dates[row.activity_id]].append((row, option, literal))
    purchases = []
    for day, visits in sorted(days.items()):
        active = [charged for start, charged in purchases if (day - start).days < visits[0][1].validity_days]
        varies = len({(option.known_minor, option.reuse_only) for _, option, _ in visits}) > 1
        for index, (row, option, literal) in enumerate(visits):
            if option.reuse_only and not varies:
                cp.add_bool_or(active).only_enforce_if(literal)
                continue
            blockers = active.copy()
            for other_index, (other, _, other_selected) in enumerate(visits):
                if index == other_index:
                    continue
                if not varies:
                    if other_index < index:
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
            if option.reuse_only:
                cp.add(charged == 0)
            else:
                purchases.append((day, charged))
                if option.known_minor:
                    yield option.known_minor * charged


def known_cost(model, rules=None):
    """Model first-use validity, continued coverage and the cost of separate tickets.

    Prefer more coverage when switching options cannot raise the total cost.
    Hard-budget category exclusions and prepaid offsets intentionally reduce the
    solver charge (possibly to zero). The plan still shows the ticket estimate.
    """
    rules = rules or model.problem.cost_rules
    if rules is None:
        return sum((row.cost.amount_minor or 0) * model.intervals[row.activity_id].present
                   for row in model.problem.activities)
    cp = model.cp
    used_tickets = defaultdict(list)
    ticket_visits = defaultdict(set)
    for identity, options in rules.activity_options.items():
        for option in options:
            if option.ticket and option.price_known and not option.held:
                ticket_visits[option.ticket].add(identity)

    def local_price(option, visits):
        return (option.price_known and not option.reuse_only
                and (option.held or ticket_visits[option.ticket] <= visits))

    def separate_child_prices(children, bundle):
        prices = {}
        for child in sorted(children):
            options = rules.activity_options[child]
            if any(not local_price(option, {child}) if option.ticket != bundle.ticket
                   else option.known_minor < bundle.known_minor for option in options):
                return None
            prices[child] = min(option.known_minor for option in options)
        return prices

    chosen = {}
    terms = [rules.fixed_minor]
    for row in sorted(model.problem.activities, key=lambda row: row.parent_activity_id is not None):
        identity = row.activity_id
        options = rules.activity_options[identity]
        present = model.intervals[identity].present
        covered = [literal for option, literal in chosen.get(row.parent_activity_id, []) if identity in option.covers]
        eligible = conjunction(cp, [present, *[~literal for literal in covered]], f"charge:{identity}") if covered else present
        choices = [cp.new_bool_var(f"ticket:{identity}:{index}") for index in range(len(options))] if len(options) > 1 else [eligible]
        if len(options) > 1:
            cp.add(sum(choices) == eligible)
            for option, literal in zip(options, choices):
                own = set(option.covers)
                if not local_price(option, {identity, *own}):
                    continue
                for bundle in options:
                    included = set(bundle.covers)
                    extra = included - own
                    if not own < included or not local_price(bundle, {identity, *included}):
                        continue
                    prices = separate_child_prices(extra, bundle)
                    if prices is None:
                        continue
                    if bundle.known_minor <= option.known_minor:
                        cp.add(sum(model.intervals[child].present for child in prices) == 0).only_enforce_if(literal)
                    else:
                        separate = sum(price * model.intervals[child].present for child, price in prices.items())
                        cp.add(separate < bundle.known_minor - option.known_minor).only_enforce_if(literal)
        chosen[identity] = list(zip(options, choices))
        for option, literal in chosen[identity]:
            if option.ticket and not option.held and option.price_known:
                used_tickets[option.ticket].append((row, option, literal))
            elif option.known_minor:
                terms.append(option.known_minor * literal)
    for uses in used_tickets.values():
        terms.extend(first_ticket_charges(model, uses))
    return sum(terms)


class Stages:
    def __init__(self, model, started):
        self.model = model
        self.cp = model.cp
        self.deadline = started + min(model.problem.budget.max_seconds, POLICY.max_seconds)
        self.cleanup_seconds = min(POLICY.solve_cleanup_seconds, model.problem.budget.max_seconds / 100)
        self.base = list(model.assumptions)
        self.fixed = []
        self.ranked = []
        self.reasons = {}
        self.deferred = []
        # False only when compare() included a want against a baseline not proven least tiring.
        self.comparison_certain = True
        self.best = None
        self.meals = sum(model.meal_hits.values())
        self.meal_guard = None
        self.preference_guards = []
        self.cost = (50 * (2 * sum(model.travel_minutes) + sum(model.idle_minutes) + sum(model.first_waits))
                     + 2 * sum(model.walking_cost))
        self.limit = PACE_LIMIT[model.problem.pace]
        self.wanted = sorted((row for row in model.problem.interests if row.priority == 'want'),
                             key=lambda row: ranked_key(row, model.problem.play_eat_focus))
        self.ranked_wants = [row for row in self.wanted if row.rank is not None]
        self.unranked_wants = [row for row in self.wanted if row.rank is None]
        self.supplements = [model.intervals[row.activity_id].present for row in model.problem.activities
                            if row.kind == 'meal' and row.origin == 'system']
        self.ties = [('session_delays', sum(model.session_delays)), ('known_cost', model.cost),
                     ('park_meal_arrivals', sum(model.park_meal_arrivals))]
        if model.problem.cost_rules and model.problem.cost_rules.remaining_minor is not None:
            self.ties.pop(1)
        # 打平用：轻松默认休息能一整段就不拆两段（总纲第 5 节第 16 层）。
        self.ties.append(('rest_pieces', sum(model.intervals[first].present for first, _ in model.split_rests.values())))
        self.ties = [(name, objective) for name, objective in self.ties if not isinstance(objective, int)]
        self.vendor_groups = daily_vendor_groups(model)
        self.report = {name: StageResult(name=name) for name in self.stage_names()}
        self.stage_deadline = self.deadline
        self.safety_deadline = self.deadline - self.cleanup_seconds
        self.work_left = min(POLICY.max_seconds, model.problem.budget.max_seconds) * POLICY.work_per_second
        self.stage_work = self.work_left
        self.wall_stopped = False
        self.search_bound = None
        self.repeat_witness = None
        self.active_stage = next(iter(self.report))
        self.first = None
        self.neighborhood = self.seed_neighborhood() if model.dense else []

    def stage_names(self):
        model = self.model
        names = []
        if model.timing_hits:
            names.append('stated_preferences')
        if model.meal_hits:
            names.append('meal_count')
        if not names or (self.limit is not None and self.wanted):
            names.append('pace_cost')
        names.extend(f'rank:{row.item_id}' for row in self.wanted if row.rank is not None or self.limit is not None)
        if self.unranked_wants:
            names.append('unranked_count')
        if model.alternative_used:
            names.append('alternatives')
        if model.rest_hits:
            names.append('afternoon_rest')
        if model.covered_days:
            names.append('interest_day_coverage')
        ranked_meals = any(row.meal_pick for row in model.problem.activities)
        if self.vendor_groups or ranked_meals:
            names.append('heavy_meal_repeats')
        if self.supplements:
            names.append('avoid_duplicate_meals')
        if ranked_meals:
            names.append('light_meal_repeats')
        names.extend(['route_cost', *(name for name, _ in self.ties)])
        return names

    def seed_neighborhood(self):
        groups = defaultdict(list)
        for row in self.model.problem.activities:
            if row.optional and row.kind in ('food', 'meal') and not row.parent_activity_id:
                key = (self.model.object_dates[row.activity_id], row.kind, tuple(row.satisfies_items), tuple(row.satisfies_meals))
                groups[key].append(row)
        omitted = []
        for (day, kind, _, _), rows in groups.items():
            offset = (day - self.model.problem.day.date).days % len(rows)
            ordered = rows[offset:] + rows[:offset]
            kept = 3 if kind == 'meal' else 1
            omitted.extend(self.model.intervals[row.activity_id].present for row in ordered[kept:])
        return omitted

    def begin(self, name):
        now = monotonic()
        if self.wall_stopped:
            self.stage_deadline = now
            return now
        self.active_stage = name
        if self.model.dense:
            # 第 16 层（rest_pieces）只用前面各层剩下的工作量，不参与前面各层的份额分配。
            names = [stage for stage in self.report if stage != 'rest_pieces' or stage == name]
            remaining = len(names) - names.index(name)
            weight = 2 if self.best is None else 1
            share = weight / (weight + remaining - 1)
            self.stage_work = self.work_left * share
            self.stage_deadline = self.safety_deadline
        else:
            # Later layers may share only the work left over by the higher-priority layers.
            self.stage_work = self.work_left
            if ('heavy_meal_repeats' in self.report and any(stage.status == 'feasible' for stage in self.report.values())
                    and name in ('heavy_meal_repeats', 'avoid_duplicate_meals', 'light_meal_repeats')):
                self.stage_work = self.work_left / 2
        self.report[name].budget_seconds = max(0, self.stage_deadline - now)
        return now

    def record(self, name, started, status, value, retained=False, bound=None):
        self.report[name] = StageResult(name=name, status=status, seconds=self.report[name].seconds + monotonic() - started, value=value,
                                       best_bound=value if status == 'optimal' else bound,
                                       wall_limit_reached=self.report[name].wall_limit_reached,
                                       budget_seconds=self.report[name].budget_seconds, retained_incumbent=retained)

    def mark_wall_limit(self):
        self.wall_stopped = True
        self.report[self.active_stage].wall_limit_reached = True

    def search(self, model, deadline, *, quick=False, conflict_core=False, first_solution=False, work=None):
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.stop_after_first_solution = first_solution
        if quick:
            solver.parameters.cp_model_probing_level = 0
            solver.parameters.symmetry_level = 0
            solver.parameters.linearization_level = 0
        if conflict_core:
            solver.parameters.cp_model_presolve = False
        solver.parameters.max_time_in_seconds = max(0, min(deadline, self.safety_deadline) - monotonic())
        solver.parameters.max_deterministic_time = min(self.work_left, self.stage_work if work is None else work)
        if (self.active_stage == 'pace_cost' and model is self.cp and not conflict_core and self.meal_guard is not None
                and self.supplements and 'light_meal_repeats' in self.report and not self.model.timing_hits):
            witness = RepeatWitness(self)
            status = solver.solve(model, witness)
            if witness.assignment is not None:
                self.repeat_witness = witness.prefix, witness.scores, witness.assignment
        else:
            status = solver.solve(model)
        spent = (solver.parameters.max_deterministic_time if status in (cp_model.UNKNOWN, cp_model.MODEL_INVALID)
                 else solver.response_proto.deterministic_time)
        self.work_left = max(0., self.work_left - spent)
        if status in (cp_model.FEASIBLE, cp_model.UNKNOWN) and monotonic() >= self.safety_deadline:
            self.mark_wall_limit()
        return solver, status

    def full_hint(self, solver, extra):
        self.cp.clear_hints()
        values = list(solver.response_proto.solution)
        for index in self.base + self.fixed:
            if index < len(values):
                values[index] = 1
        for literal in extra:
            index = literal.index
            if 0 <= index < len(values):
                values[index] = 1
            elif index < 0 and ~index < len(values):
                values[~index] = 0
        hints = self.cp.proto.solution_hint
        hints.vars.extend(range(len(values)))
        hints.values.extend(values)
        for index in self.fixed:
            if index >= len(values):
                hints.vars.append(index)
                hints.values.append(1)

    def run(self, objective, *, extra=(), assumptions=None, hint=None, conflict_core=False):
        self.search_bound = None
        quick_tail = (not self.model.dense and hint is not None and assumptions is None and not extra
                      and not conflict_core and 'heavy_meal_repeats' in self.report
                      and self.active_stage in ('heavy_meal_repeats', 'avoid_duplicate_meals', 'light_meal_repeats',
                                                'route_cost', *TIE_STAGES)
                      and any(stage.status == 'feasible' for stage in self.report.values()))
        self.cp.clear_assumptions()
        for index in [*(self.base + self.fixed if assumptions is None else assumptions), *extra]:
            self.cp.add_assumption(self.cp.get_bool_var_from_proto_index(index) if isinstance(index, int) else index)
        self.cp.clear_hints()
        if hint is not None and (self.model.dense or quick_tail) and assumptions is None:
            self.full_hint(hint, extra)
        elif hint is not None:
            for interval in self.model.intervals.values():
                self.cp.add_hint(interval.present, hint.value(interval.present))
                if hint.boolean_value(interval.present):
                    self.cp.add_hint(interval.start, hint.value(interval.start))
                    self.cp.add_hint(interval.end, hint.value(interval.end))
        if isinstance(objective, int) and objective == 0:
            self.cp.clear_objective()
        else:
            self.cp.minimize(objective)
        deadline = self.deadline if assumptions is not None or conflict_core else self.stage_deadline
        neighborhood = self.neighborhood
        local_route = quick_tail and self.active_stage in ('route_cost', *TIE_STAGES)
        if local_route:
            neighborhood = [interval.present for interval in self.model.intervals.values()]
        if (not self.model.dense and not local_route) or assumptions is not None or conflict_core:
            solver, status = self.search(self.cp, deadline, quick=quick_tail, conflict_core=conflict_core)
            if status in SOLUTIONS:
                self.search_bound = round(solver.best_objective_bound)
            return solver, status
        now = monotonic()
        seed = None
        if neighborhood and now < deadline:
            local = self.cp.clone()
            for literal in neighborhood:
                if hint is None or not hint.boolean_value(literal):
                    local.add(literal == 0)
            candidate, status = self.search(local, deadline, quick=True, work=self.stage_work * POLICY.seed_time_share)
            if status in SOLUTIONS:
                seed = candidate
                self.full_hint(seed, extra)
        solver, status = self.search(self.cp, deadline, quick=True, work=self.stage_work * (1 - POLICY.seed_time_share))
        if status in SOLUTIONS:
            self.search_bound = round(solver.best_objective_bound)
        if seed is not None and (status == cp_model.UNKNOWN or
                (status == cp_model.FEASIBLE and seed.value(objective) < solver.value(objective))):
            return seed, cp_model.FEASIBLE
        return solver, status

    def fix(self, constraint, name):
        guard = self.cp.new_bool_var(name)
        self.cp.add(constraint).only_enforce_if(guard)
        self.fixed.append(guard.index)
        return guard.index

    def compare(self, interest, baseline):
        selected = self.model.selected[interest.item_id]
        present = baseline.boolean_value(selected)
        self.comparison_certain = True
        if present and (self.limit is None or self.pace_proven):
            return True, baseline, None
        opposite, status = self.run(self.cost if self.limit is not None else 0,
                                    extra=[~selected if present else selected], hint=baseline)
        self.comparison_optimal = status == cp_model.OPTIMAL
        if status == cp_model.INFEASIBLE:
            if not present:
                self.deferred.append((interest.item_id, selected, self.fixed.copy(), self.ranked.copy()))
            return present, baseline, None
        if status not in SOLUTIONS:
            return None, baseline, None
        included, excluded = (baseline, opposite) if present else (opposite, baseline)
        delta = included.value(self.cost) - excluded.value(self.cost)
        if self.limit is None:
            return True, included, None
        exclusion = pace_exclusion(self.limit, delta)
        if status != cp_model.OPTIMAL or not self.pace_proven:
            if not present and exclusion is None:
                # The plans actually found decide even when the baseline is not proven least tiring (总纲 5.2);
                # the choice is then recorded as feasible, not optimal.
                self.comparison_certain = self.pace_proven
                return True, included, None
            if present and status == cp_model.OPTIMAL and exclusion is None:
                return True, included, None
            return None, baseline, None
        if exclusion is None:
            return True, included, None
        hits = self.model.preference_by_item.get(interest.item_id, [])
        if hits:
            hit = self.cp.new_bool_var(f"pace_exemption:{interest.item_id}")
            self.cp.add(sum(hits) >= 1).only_enforce_if(hit)
            preferred, status = self.run(0, extra=[hit], hint=included)
            if status in SOLUTIONS:
                return True, preferred, sum(hits)
            if status != cp_model.INFEASIBLE:
                return None, baseline, None
        self.reasons[interest.item_id] = exclusion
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
                                reason.update(rank_displacement(identity))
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
        status = cp_model.OPTIMAL
        for name in self.report:
            if name not in ('meal_count', 'stated_preferences') or status not in SOLUTIONS:
                break
            if name == 'stated_preferences':
                preferred = sum(self.model.timing_hits)
                status = self.advance(name, preferred, maximize=True, bound=len(self.model.timing_hits))
                if status in SOLUTIONS:
                    self.preference_guards.append(self.fix(preferred == self.best.value(preferred), name))
            else:
                possible = {need.need_id for need in self.model.problem.meal_needs for row in self.model.problem.activities
                            if need.need_id in row.satisfies_meals and need.date == self.model.object_dates[row.activity_id]}
                status = self.advance(name, self.meals, maximize=True, bound=len(possible))
                if status in SOLUTIONS:
                    self.meal_guard = self.fix(self.meals == self.best.value(self.meals), name)
        self.pace_proven = False
        if 'pace_cost' in self.report and status in SOLUTIONS:
            status = self.advance('pace_cost', self.cost)
            self.pace_proven = status == cp_model.OPTIMAL
        if self.best is None and status == cp_model.INFEASIBLE and monotonic() < self.deadline:
            diagnosis, diagnosis_status = self.run(0, conflict_core=True)
            if diagnosis_status == cp_model.INFEASIBLE:
                self.first = diagnosis
        return status

    def advance(self, name, objective, *, maximize=False, bound=None, incumbent_valid=True):
        started = self.begin(name)
        if (name == 'rest_pieces' and incumbent_valid and self.best is not None
                and self.best.value(objective) == bound):
            # 第 16 层只用前面剩下的工作量：当前方案已是一整段时不再求解，工作量或时间用完也不会把最优降成“可行”。
            self.record(name, started, 'optimal', bound, False, bound)
            return cp_model.OPTIMAL
        if self.first is not None and self.stage_deadline <= started:
            return cp_model.UNKNOWN
        target = -objective if maximize else objective
        solver, status = self.run(target, hint=self.best)
        if (name == 'meal_count' and self.model.dense and status == cp_model.FEASIBLE
                and solver.value(objective) < bound and not self.wall_stopped):
            witness = self.cp.clone()
            witness.clear_hints()
            witness.clear_objective()
            witness.add(objective == bound)
            for selected in self.model.selected.values():
                witness.add_hint(selected, 1)
            candidate, checked = self.search(witness, self.stage_deadline, quick=True, work=2 * self.stage_work)
            if checked in SOLUTIONS:
                solver, status = candidate, cp_model.OPTIMAL
        if self.first is None:
            rescue_deadline = self.deadline - self.cleanup_seconds
            if self.model.dense and status == cp_model.UNKNOWN and monotonic() < rescue_deadline:
                self.report[name].budget_seconds = rescue_deadline - started
                solver, status = self.search(self.cp, rescue_deadline, first_solution=True, work=self.work_left)
            self.first = solver
        rest_or_coverage = name in ('afternoon_rest', 'interest_day_coverage')
        retained = (status == cp_model.FEASIBLE and (self.model.dense or self.wall_stopped or rest_or_coverage)
                    and incumbent_valid and self.best is not None and self.best.value(target) < solver.value(target))
        if rest_or_coverage and status == cp_model.UNKNOWN and self.best is not None and not self.wall_stopped:
            retained, status = True, cp_model.FEASIBLE
        if retained:
            solver = self.best
        if status in SOLUTIONS:
            self.best = solver
            if bound is not None and solver.value(objective) == bound:
                status = cp_model.OPTIMAL
        value = self.best.value(objective) if status in SOLUTIONS else None
        label = 'optimal' if status == cp_model.OPTIMAL else 'feasible' if value is not None else 'skipped'
        certified = self.search_bound if not maximize or self.search_bound is None else -self.search_bound
        if bound is not None:
            certified = bound if certified is None else (min if maximize else max)(bound, certified)
        self.record(name, started, label, value, retained, certified)
        return status

    def wants(self):
        offset = 0
        while offset < len(self.ranked_wants):
            group = self.ranked_wants[offset:offset + 48]
            certified = self.batch_ranked(group) if self.limit is None and len(group) > 1 else 0
            offset += certified
            if certified < len(group):
                if not self.choose_ranked(group[certified]):
                    return False
                offset += 1
        return self.choose_unranked(self.unranked_wants)

    def batch_ranked(self, interests):
        """Certify the binary rank prefix, then keep its individual diagnosis guards."""
        upper = (1 << len(interests)) - 1
        score = sum(1 << bit for bit, row in enumerate(reversed(interests))
                    if self.best.boolean_value(self.model.selected[row.item_id]))
        certified = len(interests) - (upper - score).bit_length()
        for index, interest in enumerate(interests[:certified]):
            name = f'rank:{interest.item_id}'
            started = self.begin(name)
            if started >= self.stage_deadline:
                return index
            self.fix_rank(interest, True)
            self.record(name, started, 'optimal', 1)
        return certified

    def fix_rank(self, interest, chosen):
        selected = self.model.selected[interest.item_id]
        guard = self.fix(selected == int(chosen), f'rank:{interest.item_id}')
        self.ranked.append((interest.item_id, guard, chosen))
        return guard

    def choose_ranked(self, interest):
        name = f'rank:{interest.item_id}'
        started = self.begin(name)
        if self.stage_deadline <= started:
            return False
        selected = self.model.selected[interest.item_id]
        chosen, baseline, hit = self.compare(interest, self.best)
        proven = chosen is not None
        if not proven:
            chosen = baseline.boolean_value(selected)
        if baseline is not self.best:
            self.pace_proven = self.comparison_optimal
        self.best = baseline
        guard = self.fix_rank(interest, chosen)
        if hit is not None:
            self.cp.add(hit >= 1).only_enforce_if(self.cp.get_bool_var_from_proto_index(guard))
            solver, status = self.run(self.cost, hint=self.best)
            self.pace_proven = status == cp_model.OPTIMAL
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                self.best = solver
            proven &= self.pace_proven
        elif not proven:
            self.pace_proven = False
        self.record(name, started, 'optimal' if proven and self.comparison_certain else 'feasible', int(chosen), not proven)
        return True

    def choose_unranked(self, interests):
        if not interests:
            return True
        count = sum(self.model.selected[row.item_id] for row in interests)
        upper = len(interests)
        incumbent_eligible = True
        if self.limit is not None:
            eligibility = []
            found = []
            for interest in interests:
                name = f'rank:{interest.item_id}'
                started = self.begin(name)
                if self.stage_deadline <= started:
                    return False
                chosen, included, hit = self.compare(interest, self.best)
                proven = chosen is not None
                if chosen is None:
                    chosen = self.best.boolean_value(self.model.selected[interest.item_id])
                elif not self.comparison_certain:
                    found.append(included)
                self.record(name, started, 'optimal' if proven and self.comparison_certain else 'feasible', int(chosen), not proven)
                eligibility.append((interest, chosen, hit))
            for interest, chosen, hit in eligibility:
                selected = self.model.selected[interest.item_id]
                if not chosen:
                    self.fix(selected == 0, f"unranked_excluded:{interest.item_id}")
                elif hit is not None:
                    self.cp.add(hit >= 1).only_enforce_if(selected)

            def admissible(solution):
                return not any(solution.boolean_value(self.model.selected[row.item_id])
                               and (not chosen or (hit is not None and not solution.value(hit)))
                               for row, chosen, hit in eligibility)

            # A plan that let a want in against an unproven baseline already meets every earlier layer; counting
            # starts from it, so a search that finds nothing better still keeps that want (总纲 5.2).
            options = [solution for solution in (self.best, *found) if admissible(solution)]
            if options:
                self.best = max(options, key=lambda solution: solution.value(count))
            else:
                incumbent_eligible = False
            upper = sum(chosen for _, chosen, _ in eligibility)
        if self.limit is None or self.meal_guard is not None:
            self.deferred.extend((row.item_id, self.model.selected[row.item_id], self.fixed.copy(), self.ranked.copy())
                                 for row in interests if row.item_id not in self.reasons)
        if incumbent_eligible and upper == self.best.value(count) and any(stage.status == 'feasible' for stage in self.report.values()):
            started = self.begin('unranked_count')
            self.record('unranked_count', started, 'optimal', upper)
        elif self.advance('unranked_count', count, maximize=True, bound=upper, incumbent_valid=incumbent_eligible) not in SOLUTIONS:
            return False
        self.fix(count == self.best.value(count), "unranked_count")
        return True

    def minimize_repeats(self, name, count):
        if isinstance(count, int):
            self.report[name] = StageResult(name=name, status='optimal', value=count, best_bound=count)
            return True
        if self.advance(name, count, bound=0, incumbent_valid=False) not in SOLUTIONS:
            return False
        self.fix(count == self.best.value(count), name)
        return True

    def meal_objectives(self):
        heavy = {}
        if 'heavy_meal_repeats' in self.report:
            heavy = heavy_meal_terms(self.model, self.vendor_groups, conjunction)
            yield 'heavy_meal_repeats', sum(heavy.values())
        if self.supplements:
            yield 'avoid_duplicate_meals', sum(self.supplements)
        if 'light_meal_repeats' in self.report:
            yield 'light_meal_repeats', sum(light_meal_terms(self.model, heavy, conjunction))

    def supplement_lower_bound(self):
        """Each non-supplement stop covers at most one slot and consumes its interest."""
        non_system = set()
        for row in self.model.problem.activities:
            if row.activity_id in self.model.meal_covers and not (row.kind == 'meal' and row.origin == 'system'):
                non_system.add(('item', row.satisfies_items[0]) if row.satisfies_items else ('activity', row.activity_id))
        return max(0, self.best.value(self.meals) - len(non_system))

    def fixed_outcomes(self, solution):
        terms = [*self.model.selected.values(), self.meals, sum(self.model.alternative_used.values()), sum(self.model.rest_hits),
                 sum(self.model.covered_days)]
        return tuple(solution.value(term) for term in terms)

    def repeat_values(self, solution):
        def both(cp, literals, name):
            return all(literals)

        heavy = heavy_meal_terms(self.model, self.vendor_groups, both, solution)
        light = light_meal_terms(self.model, heavy, both, solution)
        return sum(heavy.values()), solution.value(sum(self.supplements)), sum(light)

    def certify_repeat_bounds(self, objectives):
        bounds = (0, self.supplement_lower_bound(), 0)
        started = self.begin(objectives[0][0])
        if self.wall_stopped:
            return 0
        solver = self.best
        scores = self.repeat_values(solver)
        if self.repeat_witness is not None:
            prefix, stored_scores, stored = self.repeat_witness
            if stored_scores < scores and prefix == self.fixed_outcomes(solver):
                solver, scores = stored, stored_scores
        if scores != bounds and self.work_left > 0:
            found = self.search_repeat_witness(objectives, bounds)
            if found is not None:
                solver, scores = found, bounds
            elif self.work_left > 0 or self.wall_stopped:
                self.report[objectives[0][0]].seconds += monotonic() - started
                return 0
        improved = solver is not self.best
        self.best = solver
        for index, ((name, objective), bound, value) in enumerate(zip(objectives, bounds, scores, strict=True)):
            if value != bound and not improved:
                if index == 0:
                    self.report[name].seconds += monotonic() - started
                return index
            if index:
                started = self.begin(name)
            self.fix(objective == value, name)
            self.record(name, started, 'optimal' if value == bound else 'feasible', value, value != bound, bound)
        return len(objectives)

    def search_repeat_witness(self, objectives, bounds):
        trial = self.cp.clone()
        trial.clear_assumptions()
        trial.clear_hints()
        trial.clear_objective()
        trial.add_assumptions([trial.get_bool_var_from_proto_index(index) for index in self.base + self.fixed])
        for (_, objective), bound in zip(objectives, bounds, strict=True):
            trial.add(objective == bound)
        groups = defaultdict(list)
        for row in self.model.problem.activities:
            present = self.model.intervals[row.activity_id].present
            if row.dining:
                groups['vendor', row.dining.vendor_id].append(present)
                for dish_id in dict.fromkeys(row.dining.dishes()):
                    groups['dish', dish_id].append(present)
            elif row.kind not in ('meal', 'food'):
                trial.add(present == int(self.best.boolean_value(present)))
        for group in groups.values():
            trial.add_at_most_one(group)
        solver, status = self.search(trial, self.stage_deadline, quick=True,
                                     work=min(2 * self.stage_work, self.work_left / 3))
        return solver if status in SOLUTIONS else None

    def route_objective(self):
        ranks = sum((row.meal_pick.rank - 1) * self.model.intervals[row.activity_id].present
                    for row in self.model.problem.activities if row.meal_pick)
        park_meals = sum(self.model.intervals[row.activity_id].present for row in self.model.problem.activities
                         if row.is_in_park_meal())
        return self.cost + POLICY.meal_rank_step_min * 100 * ranks + POLICY.in_park_meal_penalty_min * 100 * park_meals

    def finish(self):
        if self.model.alternative_used:
            # 篮子里同一道菜的几家想去的店，吃饭、想去的都不少排时，尽量只去一家、其余作备选（总纲第 5 节第 6 层、第 6 节 VA1）。
            used = sum(self.model.alternative_used.values())
            if self.advance('alternatives', used, maximize=True, bound=len(self.model.alternative_used)) not in SOLUTIONS:
                return False
            self.fix(used == self.best.value(used), "alternatives")
        if self.model.rest_hits:
            rest = sum(self.model.rest_hits)
            if self.advance('afternoon_rest', rest, maximize=True) not in SOLUTIONS:
                return False
            self.fix(rest == self.best.value(rest), "afternoon_rest")
        if self.model.covered_days:
            covered = sum(self.model.covered_days)
            if self.advance('interest_day_coverage', covered, maximize=True, bound=len(self.model.covered_days)) not in SOLUTIONS:
                return False
            self.fix(covered == self.best.value(covered), "interest_day_coverage")
        objectives = self.meal_objectives()
        if ('light_meal_repeats' in self.report and self.supplements and self.meal_guard is not None
                and any(stage.status == 'feasible' for stage in self.report.values())):
            objectives = list(objectives)
            objectives = objectives[self.certify_repeat_bounds(objectives):]
        for name, count in objectives:
            if not self.minimize_repeats(name, count):
                return False
        self.final_cost = route_cost = self.route_objective()
        if self.advance('route_cost', route_cost, bound=0) not in SOLUTIONS:
            return False
        previous = route_cost
        for name, objective in self.ties:
            self.fix(previous == self.best.value(previous), "route_tie")
            if self.advance(name, objective, bound=0) not in SOLUTIONS:
                return False
            previous = objective
        return True


def optimize(model, started, *, meal_first=False):
    stages = Stages(model, started)
    if meal_first:
        stages.report = {'meal_count': stages.report['meal_count'], **stages.report}
    try:
        certified = None if meal_first else pattern_solution(stages)
    except PatternLimit:
        certified = None
    if certified is not None:
        return certified
    status = stages.preferences_and_meals()
    meal_reasons = {}
    if stages.best is not None and status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        complete = not stages.wall_stopped and stages.wants() and stages.finish()
        complete = complete and all(row.status == 'optimal' for row in stages.report.values())
        status = cp_model.OPTIMAL if complete else cp_model.FEASIBLE
        stages.deferred = [row for row in stages.deferred if not stages.best.boolean_value(row[1])]
        if complete:
            stages.diagnose()
            for item, selected in model.selected.items():
                if not stages.best.boolean_value(selected):
                    stages.reasons.setdefault(item, {"reason": "no_feasible_time"})
    if status == cp_model.UNKNOWN and stages.best is not None:
        status = cp_model.FEASIBLE
    if status in (cp_model.FEASIBLE, cp_model.UNKNOWN) and (stages.wall_stopped or monotonic() >= stages.safety_deadline):
        stages.mark_wall_limit()
    if not stages.wall_stopped and (status == cp_model.OPTIMAL or (status == cp_model.FEASIBLE and not model.dense)):
        meal_reasons = stages.diagnose_meals()
    objective = stages.best.value(getattr(stages, "final_cost", stages.cost)) / 100 if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
    return stages.best or stages.first, status, stages.reasons, meal_reasons, objective, list(stages.report.values())
