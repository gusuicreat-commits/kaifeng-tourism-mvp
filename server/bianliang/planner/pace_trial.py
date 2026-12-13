from collections import defaultdict
from time import monotonic

from ortools.sat.python import cp_model

from .scoring import Stages
from .solver import build_model, keep_alternatives, read_schedule, satisfied_items


def insertion_schedule(problem, schedule, item_id, deadline):
    scheduled = {row.activity_id: row for row in schedule}
    targets = [row for row in problem.activities if item_id in row.satisfies_items]
    if not targets or monotonic() >= deadline:
        return None
    model = build_model(problem)
    present = {identity: interval.present for identity, interval in model.intervals.items()}
    selected = satisfied_items(model, scheduled.keys())
    keep_alternatives(model, scheduled.keys())
    for identity, flag in model.selected.items():
        model.cp.add(flag == int(identity == item_id or identity in selected))

    parents = defaultdict(list)
    for row in targets:
        if row.parent_activity_id:
            parents[row.parent_activity_id].append(present[row.activity_id])
    destinations = defaultdict(list)
    for row in problem.activities:
        if item_id not in row.satisfies_items:
            key = (row.kind, row.loc_id, row.item_id, tuple(sorted(row.satisfies_items)),
                   row.dining.vendor_id if row.dining else None, tuple(sorted(set(row.dining.dishes()))) if row.dining else ())
            destinations[key].append(row.activity_id)
    for options in destinations.values():
        kept = scheduled.keys() & set(options)
        if not kept:
            for identity in options:
                model.cp.add(present[identity] <= sum(parents.get(identity, ())))
            continue
        model.cp.add(sum(present[identity] for identity in options) == len(kept))
        for identity in kept:
            slot = scheduled[identity].meal_need_id
            if isinstance(slot, str):
                model.cp.add(sum(model.meal_covers.get(option, {}).get(slot, 0) for option in options) >= 1)
    for rest in model.problem.rests:
        model.cp.add(present[rest.rest_id] == int(rest.rest_id in scheduled))

    stages = Stages(model, monotonic())
    model.cp.minimize(stages.route_objective())
    if monotonic() >= deadline:
        return None
    solver, status = stages.search(model.cp, deadline, quick=model.dense)
    if status == cp_model.OPTIMAL and monotonic() < deadline:
        return read_schedule(model, solver)
    return None
