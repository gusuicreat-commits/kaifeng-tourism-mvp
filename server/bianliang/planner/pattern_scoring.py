"""Certify layered scores by joining exact daily tables on disjoint interest masks."""

from time import monotonic

from ortools.sat.python import cp_model

from .contract import StageResult
from .day_patterns import day_table, join_days, prepare_day
from .policy import coverage_groups, pace_exclusion, rank_displacement, selection_bounds


def permitted_masks(problem, bits, masks):
    must = sum(bits[row.item_id] for row in problem.interests if selection_bounds(row)[0])
    backup = sum(bits[row.item_id] for row in problem.interests if not selection_bounds(row)[1])
    groups = [sum(bits[item] for item in items) for _, items in coverage_groups(problem)]
    return {mask: score[0] for mask, score in masks.items()
            if mask & must == must and not mask & backup and all(mask & group for group in groups)}


def eligible_masks(stages, bits, costs, scores, reasons, times):
    # Mirrors scoring.py Stages.choose_ranked / choose_unranked over enumerated masks.
    unranked = sum(bits[row.item_id] for row in stages.unranked_wants)
    excluded = 0
    for interest in stages.wanted:
        bit = bits[interest.item_id]
        name = f'rank:{interest.item_id}'
        if name in stages.report:
            started = monotonic()
            included = min((cost for mask, cost in costs.items() if mask & bit), default=None)
            omitted = min((cost for mask, cost in costs.items() if not mask & bit), default=None)
            chosen = included is not None
            if chosen and omitted is not None and stages.limit is not None:
                exclusion = pace_exclusion(stages.limit, included - omitted)
                if exclusion:
                    chosen = False
                    reasons[interest.item_id] = exclusion
            scores[name] = int(chosen)
            if interest.rank is not None:
                before = possible_items(costs) if chosen else 0
                costs = {mask: cost for mask, cost in costs.items() if bool(mask & bit) == chosen}
                if chosen:
                    # In scoring.py Stages.diagnose this is the first infeasible prefix of higher ranks.
                    displaced = before & ~possible_items(costs)
                    for item in stages.wanted:
                        if displaced & bits[item.item_id]:
                            reasons[item.item_id] = rank_displacement(interest.item_id)
            elif not chosen:
                excluded |= bit
            times[name] = monotonic() - started
    started = monotonic()
    masks = [mask for mask in costs if not mask & excluded]
    if masks and unranked:
        count = scores['unranked_count'] = max((mask & unranked).bit_count() for mask in masks)
        masks = [mask for mask in masks if (mask & unranked).bit_count() == count]
        times['unranked_count'] = monotonic() - started
    return masks


def possible_items(masks):
    union = 0
    for mask in masks:
        union |= mask
    return union


def pattern_solution(stages, *, money_items=None):
    problem = stages.model.problem
    if (not stages.model.dense or problem.pace == 'relaxed' or problem.rests or problem.free_days
            or problem.required_options or problem.reduce_walking_dates or problem.walking_hard
            or any(row.timing for row in problem.interests) or len(problem.interests) > 10
            or len(problem.activities) > 400 or (problem.cost_rules and problem.cost_rules.remaining_minor is not None)):
        return None
    started = monotonic()
    deadline = stages.deadline - stages.cleanup_seconds
    bits = {row.item_id: 1 << index for index, row in enumerate(problem.interests)}
    days = [prepare_day(problem, day, bits, (stages.model.mode_choices or {}).get(day.date)) for day in problem.trip_days]
    if not all(days):
        return None
    slots = sum(len(day.windows) for day in days)
    scores = {'meal_count': slots}
    reasons = {}
    times = {}
    prepared = monotonic()
    times['meal_count'] = prepared - started
    if money_items is None:
        costs = permitted_masks(problem, bits, join_days([day_table(day, deadline) for day in days]))
        if not costs:
            return None
        if 'pace_cost' in stages.report:
            scores['pace_cost'] = min(costs.values())
            times['pace_cost'] = monotonic() - prepared
        else:
            times['meal_count'] = monotonic() - started
        masks = eligible_masks(stages, bits, costs, scores, reasons, times)
    else:
        masks = [sum(bits[item] for item in money_items)]
    if not masks:
        return None
    permitted = possible_items(masks)
    meal_items = sum({row.item for day in days for row in day.rows if row.slot}) & permitted
    spare = meal_items.bit_count() - slots
    if spare < 0:
        return None
    route_started = monotonic()
    final = join_days([day_table(day, deadline, required=permitted, meal_items=meal_items, spare=spare,
                                 money_first=money_items is not None) for day in days])
    options = [(final[mask], mask) for mask in masks if mask in final]
    if not options:
        return None
    (first, second, path), selected = min(options)
    route, price = (first, second) if money_items is None else (second, first)
    for interest in stages.wanted if money_items is None else ():
        bit = bits[interest.item_id]
        if selected & bit or interest.item_id in reasons:
            continue
        # Defer to the general diagnosis if higher ranks or meals could displace a reachable visit.
        for day in days:
            for row in day.rows:
                if row.item == bit and (row.location == day.origin or any(
                        day.minutes[other, row.location] <= 1440 for other in range(len(day.minutes)) if other != row.location)):
                    return None
        reasons[interest.item_id] = {'reason': 'no_feasible_time'}
    scores.update(route_cost=route, known_cost=price + (problem.cost_rules.fixed_minor if problem.cost_rules else 0))
    bounds = {name: (objective, 0) for name, objective in stages.meal_objectives()}
    if stages.model.covered_days:
        bounds['interest_day_coverage'] = sum(stages.model.covered_days), len(stages.model.covered_days)
    scores.update({name: bound for name, (_, bound) in bounds.items()})
    times['route_cost'] = monotonic() - route_started
    names = stages.report.keys() if money_items is None else ("known_cost", "route_cost")
    if any(name not in scores for name in names):
        return None
    verification = monotonic()
    witness = stages.cp.clone()
    for objective, bound in bounds.values():
        witness.add(objective == bound)
    witness.name = 'day_pattern_witness'
    starts = {step[0]: step[1] for step in path}
    if money_items is not None:
        # Every quoted leg in the DP witness must use the same mode in the CP model.
        by_id = {row.activity_id: row for row in problem.activities}
        chosen = {}
        for day in problem.trip_days:
            origin, return_mode = day.start.loc_id, 0
            for identity, _, incoming, back in path:
                row = by_id[identity]
                if (row.date or problem.day.date) != day.date:
                    continue
                edge = day.date, (origin, row.loc_id)
                if chosen.setdefault(edge, incoming) != incoming:
                    return None
                origin, return_mode = row.loc_id, back
            edge = day.date, (origin, day.end.loc_id)
            if chosen.setdefault(edge, return_mode) != return_mode:
                return None
        for edge, variable in stages.model.mode_indices.items():
            witness.add(variable == chosen.get(edge, 0))
    for identity, interval in stages.model.intervals.items():
        witness.add(interval.present == int(identity in starts))
        if identity in starts:
            witness.add(interval.start == starts[identity])
    witness.add(stages.route_objective() == route)
    witness.add(stages.model.cost == scores['known_cost'])
    witness.add(stages.meals == slots)
    solver, status = stages.search(witness, deadline, quick=True)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    last = list(names)[-1]
    times[last] = times.get(last, 0) + monotonic() - verification
    report = [StageResult(name=name, status='optimal', value=scores[name], best_bound=scores[name],
                          seconds=times.get(name, 0), budget_seconds=max(0, deadline - started)) for name in names]
    return solver, cp_model.OPTIMAL, reasons, {}, route / 100, report
