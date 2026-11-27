"""Replay both S22 inputs from read-only local snapshots and print per-solve evidence."""

import argparse
import hashlib
import json
from contextlib import ExitStack
from time import monotonic
from unittest.mock import patch

from ortools.sat.python import cp_model

from bianliang.planner.contract import PlannerInput
from bianliang.planner.scoring import Stages
from bianliang.planner.solver import solve
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from scripts.s22_meals import load, meal_rows, replay
from scripts.s28_inputs import variants, replay_variant


def profile(snapshot):
    problem = PlannerInput.model_validate(snapshot['planner_input'])
    calls = []
    fixes = []
    searches = []
    run = Stages.run
    fix = Stages.fix
    models = []

    def measured(stages, objective, **kwargs):
        start = monotonic()
        first_search = len(searches)
        solver, status = run(stages, objective, **kwargs)
        seconds = monotonic() - start
        proto = stages.cp.proto
        if not models:
            models.append(proto)
        calls.append(dict(seconds=round(seconds, 4), budget=round(solver.parameters.max_time_in_seconds, 4),
                          status=solver.status_name(status), value=solver.value(objective) if status in
                          (cp_model.OPTIMAL, cp_model.FEASIBLE) else None, vars=len(proto.variables),
                          constraints=len(proto.constraints), searches=searches[first_search:]))
        return solver, status

    def fixed(stages, constraint, name):
        fixes.append((len(calls), name))
        return fix(stages, constraint, name)

    def measured_search(stages, model, deadline, **kwargs):
        start = monotonic()
        solver, status = search(stages, model, deadline, **kwargs)
        kind = 'witness' if model.name == 'day_pattern_witness' else 'full' if model is stages.cp else 'seed'
        searches.append(dict(model=kind, status=solver.status_name(status),
                             value=solver.objective_value if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
                             seconds=round(monotonic() - start, 4), budget=round(solver.parameters.max_time_in_seconds, 4)))
        return solver, status

    with ExitStack() as stack:
        stack.enter_context(patch.object(Stages, 'run', measured))
        stack.enter_context(patch.object(Stages, 'fix', fixed))
        if search := getattr(Stages, 'search', None):
            stack.enter_context(patch.object(Stages, 'search', measured_search))
        result = solve(problem)
    for proto in models:
        arcs = sum(len(row.circuit.tails) for row in proto.constraints if row.has_circuit())
        optional = sum(row.has_interval() and len(row.enforcement_literal) > 0 for row in proto.constraints)
        for call in calls:
            call.update(arcs=arcs, optional_intervals=optional)
    if result.schedule is None:
        return dict(status=result.stop_reason, seconds=result.solve_seconds, calls=calls, fixes=fixes,
                    stages=getattr(result, 'stage_report', []), meals=[], days=[], review=None)
    days = candidate_days(snapshot, result.schedule)
    schedule = [row.model_dump(mode='json', include={'activity_id', 'date', 'start', 'end'}) for row in result.schedule]
    schedule_hash = hashlib.sha256(json.dumps(schedule, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    facts = snapshot['available_facts']
    vendors = {identity: facts['place'].get(row['place_id'], {}).get('name') for identity, row in facts['vendor'].items()}
    return dict(status=result.stop_reason, seconds=result.solve_seconds, calls=calls, fixes=fixes,
                stages=getattr(result, 'stage_report', []), meals=list(meal_rows(snapshot, result.schedule)),
                witness_searches=[row for row in searches if row['model'] == 'witness'],
                schedule_hash=schedule_hash, schedule=[dict(id=row['activity_id'], date=day['date'],
                    title=row['title'], start=row['start'], end=row['end']) for day in days for row in day['activities']],
                days=[dict(date=day['date'], dining=[dict(title=row['title'], slots=row['satisfies_meals'],
                    dining=row['dining'], vendor=vendors.get(row['dining']['vendor_id']),
                    dish=facts['food'].get(row['dining'].get('dish_id'), {}).get('name'),
                    pick=row.get('meal_pick'), start=row['start'], end=row['end'])
                    for row in day['activities'] if row.get('dining')],
                    travel=sum(leg['estimate']['minutes'] for leg in day['transfers'])
                    if all(leg['estimate'] for leg in day['transfers']) else None) for day in days],
                review=review(snapshot, result.schedule))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', choices=['frozen', 'rebuilt', *variants], required=True)
    parser.add_argument('--runs', type=int, default=3)
    args = parser.parse_args()
    version, cache = load('15a4aded-e235-41b5-a1a7-88027f398646')
    if args.input in variants:
        snapshot = replay_variant(version, cache, args.input)
    else:
        snapshot = version['fact_snapshot'] if args.input == 'frozen' else replay(version, cache)[0]
    digest = hashlib.sha256(json.dumps(snapshot['planner_input'], sort_keys=True).encode()).hexdigest()
    for index in range(args.runs):
        print(json.dumps(dict(input=args.input, digest=digest, run=index + 1, **profile(snapshot)),
                         default=lambda item: item.model_dump(mode='json'), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
