"""Find a lower-cost witness while keeping the primary itinerary's higher priorities."""
from time import monotonic

from ortools.sat.python import cp_model

from .contract import StageResult
from .day_patterns import PatternLimit
from .pattern_scoring import pattern_solution
from .scoring import Stages, known_cost
from .solver import build_model, keep_alternatives, read_schedule, satisfied_items


def money_solution(problem, primary, mode_choices, full_cost_rules, *, budget_seconds):
    started = monotonic()
    problem = problem.model_copy(update={"budget": problem.budget.model_copy(update={"max_seconds": budget_seconds})})
    model = build_model(problem, mode_choices=mode_choices)
    stages = Stages(model, started)
    present = {row.activity_id for row in primary.schedule}
    items = satisfied_items(model, present)
    keep_alternatives(model, present)
    for identity, selected in model.selected.items():
        model.cp.add(selected == int(identity in items))

    # Protect the achieved scores, including meal repetition, ahead of route and price.
    # The pace score in the primary report is a pre-selection baseline, not a final bound.
    primary_values = {row.name: row.value for row in primary.stage_report}
    higher = [('stated_preferences', sum(model.timing_hits)), ('meal_count', sum(model.meal_hits.values())),
              ('afternoon_rest', sum(model.rest_hits)), ('interest_day_coverage', sum(model.covered_days)),
              *stages.meal_objectives()]
    for name, expr in higher:
        if name in stages.report:
            value = primary_values.get(name)
            if value is None:
                return None
            model.cp.add(expr == value)

    route = stages.route_objective()
    price = (known_cost(model, full_cost_rules) + sum(model.full_transfer_cost)
             if full_cost_rules is not None else model.cost)
    certified = None
    if full_cost_rules is None:
        try:
            certified = pattern_solution(stages, money_items=items)
        except PatternLimit:
            pass
    if certified is not None:
        solver, _, _, _, _, report = certified
        # The daily tables certify the opposite lexicographic order in this search.
        by_name = {row.name: row for row in report}
        report = [by_name[name] for name in ('known_cost', 'route_cost') if name in by_name]
        complete = True
    else:
        # Include the already selected schedule as a hint in the unrestricted route/model search.
        scheduled = {row.activity_id: row for row in primary.schedule}
        for identity, interval in model.intervals.items():
            row = scheduled.get(identity)
            model.cp.add_hint(interval.present, int(row is not None))
            if row:
                model.cp.add_hint(interval.start, row.start)
                model.cp.add_hint(interval.end, row.end)
        for index in model.mode_indices.values():
            model.cp.add_hint(index, 0)
        objectives = [('known_cost', price), ('route_cost', route),
                      *((name, obj) for name, obj in stages.ties if name != 'known_cost')]
        solver = None
        report = []
        for name, objective in objectives:
            before = monotonic()
            if name == 'rest_pieces' and solver is not None and solver.value(objective) == 0:
                # 与主方案相同：已是一整段时直接记最优，不再花剩余预算。
                report.append(StageResult(name=name, status='optimal', value=0, best_bound=0, seconds=monotonic() - before))
                model.cp.add(objective == 0)
                continue
            model.cp.minimize(objective)
            trial, status = stages.search(model.cp, stages.safety_deadline, quick=model.dense)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                break
            value = trial.value(objective)
            if solver is None or value <= solver.value(objective):
                solver = trial
            value = solver.value(objective)
            report.append(StageResult(name=name, status='optimal' if status == cp_model.OPTIMAL else 'feasible',
                                      value=value, best_bound=round(trial.best_objective_bound), seconds=monotonic()-before))
            model.cp.add(objective == value)
        if solver is None:
            return None
        complete = len(report) == len(objectives) and all(row.status == 'optimal' for row in report)

    modes = {(day, pair): solver.value(index) for (day, pair), index in model.mode_indices.items()
             if solver.value(index)}
    schedule = read_schedule(model, solver)
    alternative = primary.model_copy(update={
        "schedule": schedule, "solve_seconds": monotonic() - started, "stage_report": report,
        "stop_reason": "optimal" if complete else "time_limit_feasible",
        "objective": solver.value(route) / 100 if not certified else certified[4],
        "not_selected": [],  # candidate presentation takes its selected items from the schedule
    })
    return alternative, modes
