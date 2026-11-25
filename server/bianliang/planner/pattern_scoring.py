"""Certify layered scores by joining exact daily tables on disjoint interest masks."""

from time import monotonic

from ortools.sat.python import cp_model

from .contract import StageResult
from .day_patterns import day_table, join_days, prepare_day


def permitted_masks(problem, bits, masks):
    must = sum(bits[row.item_id] for row in problem.interests if row.priority == 'must')
    backup = sum(bits[row.item_id] for row in problem.interests if row.priority == 'backup')
    groups = []
    if problem.coverage_required():
        exempt = {row.group for row in problem.coverage_exceptions}
        groups = [sum(bits[row.item_id] for row in problem.interests if row.group == group)
                  for group in set(problem.participating_groups) - exempt]
        if exempt:
            groups.append(sum(bits.values()))
    return {mask: score[0] for mask, score in masks.items()
            if mask & must == must and not mask & backup and all(mask & group for group in groups)}


def eligible_masks(stages, bits, costs, scores, reasons, times):
    unranked = 0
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
                delta = included - omitted
                if delta > 100 * stages.limit:
                    chosen = False
                    reasons[interest.item_id] = {'reason': 'pace_cost_exceeded', 'delta_minutes': (delta + 499) // 500 * 5}
            scores[name] = int(chosen)
            if interest.rank is not None:
                costs = {mask: cost for mask, cost in costs.items() if bool(mask & bit) == chosen}
            elif not chosen:
                excluded |= bit
            times[name] = monotonic() - started
        if interest.rank is None:
            unranked |= bit
    started = monotonic()
    masks = [mask for mask in costs if not mask & excluded]
    if masks and unranked:
        count = scores['unranked_count'] = max((mask & unranked).bit_count() for mask in masks)
        masks = [mask for mask in masks if (mask & unranked).bit_count() == count]
        times['unranked_count'] = monotonic() - started
    return masks


def pattern_solution(stages):
    problem = stages.model.problem
    if (not stages.model.dense or problem.pace == 'relaxed' or problem.rests or problem.free_days
            or problem.required_options or problem.reduce_walking_dates or problem.walking_hard
            or any(row.timing for row in problem.interests) or len(problem.interests) > 10
            or len(problem.activities) > 400 or (problem.cost_rules and problem.cost_rules.remaining_minor is not None)):
        return None
    started = monotonic()
    deadline = stages.deadline - stages.cleanup_seconds
    bits = {row.item_id: 1 << index for index, row in enumerate(problem.interests)}
    days = [prepare_day(problem, day, bits) for day in problem.trip_days]
    if not all(days):
        return None
    slots = sum(len(day.windows) for day in days)
    scores = {'meal_count': slots}
    reasons = {}
    times = {}
    prepared = monotonic()
    times['meal_count'] = prepared - started
    costs = permitted_masks(problem, bits, join_days([day_table(day, deadline) for day in days]))
    if not costs:
        return None
    if 'pace_cost' in stages.report:
        scores['pace_cost'] = min(costs.values())
        times['pace_cost'] = monotonic() - prepared
    else:
        times['meal_count'] = monotonic() - started
    masks = eligible_masks(stages, bits, costs, scores, reasons, times)
    if not masks:
        return None
    permitted = 0
    for mask in masks:
        permitted |= mask
    meal_items = sum({row.item for day in days for row in day.rows if row.slot}) & permitted
    spare = meal_items.bit_count() - slots
    if spare < 0:
        return None
    route_started = monotonic()
    final = join_days([day_table(day, deadline, required=permitted, meal_items=meal_items, spare=spare) for day in days])
    options = [(final[mask], mask) for mask in masks if mask in final]
    if not options:
        return None
    (route, price, path), selected = min(options)
    for interest in stages.wanted:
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
    scores.update(route_cost=route, known_cost=price + (problem.cost_rules.fixed_minor if problem.cost_rules else 0),
                  interest_day_coverage=len(days), heavy_meal_repeats=0, avoid_duplicate_meals=0, light_meal_repeats=0)
    times['route_cost'] = monotonic() - route_started
    if stages.report.keys() - scores.keys():
        return None
    verification = monotonic()
    witness = stages.cp.clone()
    witness.name = 'day_pattern_witness'
    starts = dict(path)
    for identity, interval in stages.model.intervals.items():
        witness.add(interval.present == int(identity in starts))
        if identity in starts:
            witness.add(interval.start == starts[identity])
    witness.add(stages.cost == route)
    witness.add(stages.model.cost == scores['known_cost'])
    witness.add(stages.meals == slots)
    solver, status = stages.search(witness, deadline, quick=True)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    last = next(reversed(stages.report))
    times[last] = times.get(last, 0) + monotonic() - verification
    report = [StageResult(name=name, status='optimal', value=scores[name], best_bound=scores[name],
                          seconds=times.get(name, 0), budget_seconds=max(0, deadline - started)) for name in stages.report]
    return solver, cp_model.OPTIMAL, reasons, {}, route / 100, report
