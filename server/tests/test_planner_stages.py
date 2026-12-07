from datetime import timedelta
from itertools import product
from time import monotonic

from ortools.sat.python import cp_model

from bianliang.planner.contract import InterestTiming
from bianliang.planner.scoring import Stages
from bianliang.planner.solver import Model, solve
from tests.planning_helpers import DAY
from tests.test_planner import activity, problem


def test_dense_relaxed_trip_reaches_meal_bound_reproducibly(unhurried_planner_clock):
    template = problem().day
    shops = [f'shop-{index}' for index in range(6)]
    parks = [f'park-{index}' for index in range(5)]
    dishes = ['tea', 'noodles', 'soup']
    places = ['here', 'remote', *shops]
    days, activities, needs, transfers = [], [], [], []
    for offset in range(3):
        day = template.date + timedelta(days=offset)
        days.append(dict(template.model_dump(), date=day, window_start=450, window_end=1200))
        for park in parks:
            activities.append(activity(f'{day}-{park}', 60, date=day, item_id=park, satisfies_items=[park]))
        for meal, start in [('breakfast', 450), ('lunch', 660), ('dinner', 1020)]:
            slot = f'{day}-{meal}'
            needs.append(dict(need_id=slot, date=day, meal=meal, window_start=start, window_end=start+60, stay_min=30))
            for index in range(6):
                activities.append(activity(f'{slot}-{index}', 30, date=day, kind='meal', origin='system', item_id=None,
                    satisfies_items=[], satisfies_meals=[slot], loc_id='remote' if index < 3 else 'here',
                    earliest_start=450, latest_end=1200))
        for dish in dishes:
            for index, shop in enumerate(shops):
                activities.append(activity(f'{day}-{dish}-{shop}', 45, date=day, kind='food', item_id=dish,
                    satisfies_items=[dish], satisfies_meals=[f'{day}-lunch', f'{day}-dinner'], loc_id=shop,
                    earliest_start=500+index*10, latest_end=1200, dining=dict(vendor_id=shop, dish_id=dish)))
        for origin_index, origin in enumerate(places):
            for target_index, target in enumerate(places):
                if origin != target:
                    minutes = 40 if 'remote' in (origin, target) else 5 + 3 * abs(origin_index-target_index)
                    transfers.append(dict(date=day, from_loc=origin, to_loc=target, minutes=minutes, mode='taxi', source_ref={}))
    request = problem(activities, days=days, day=days[0], meal_needs=needs, transfers=transfers, pace='relaxed',
                      priorities={item: 'want' for item in [*parks[1:], *dishes]}, budget={'max_seconds': 19, 'workers': 1})
    first, second = solve(request), solve(request)
    for result in (first, second):
        meals = result.stage_report[0]
        assert (meals.name, meals.status, meals.value, meals.best_bound) == ('meal_count', 'optimal', 9, 9)
        assert {row.meal_need_id for row in result.schedule if row.meal_need_id} == {need.need_id for need in request.meal_needs}
    assert first.schedule == second.schedule
    assert [(row.status, row.value, row.best_bound) for row in first.stage_report] == [
        (row.status, row.value, row.best_bound) for row in second.stage_report]


def selection_scores(request, prune):
    model = Model(request)
    model.dense = prune
    model.activities()
    model.route()
    model.cp.minimize(sum(model.travel_minutes) + sum(model.idle_minutes))
    arcs = {(source, target) for row in model.cp.proto.constraints if row.has_circuit()
            for source, target in zip(row.circuit.tails, row.circuit.heads)}
    scores = {}
    for selected in product([False, True], repeat=len(request.activities)):
        model.cp.clear_assumptions()
        for row, active in zip(request.activities, selected):
            present = model.intervals[row.activity_id].present
            model.cp.add_assumption(present if active else ~present)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        status = solver.solve(model.cp)
        assert status in (cp_model.OPTIMAL, cp_model.INFEASIBLE)
        if status == cp_model.OPTIMAL:
            scores[selected] = solver.objective_value
    return arcs, scores


def test_pruned_arcs_preserve_every_feasible_selection_and_its_optimum():
    def meal(identity, slots):
        return activity(identity, 30, item_id=None, satisfies_items=[], kind='meal', origin='system', satisfies_meals=slots)

    options = [meal('one', ['lunch']), meal('two', ['lunch']), meal('flex', ['lunch', 'dinner']),
               activity('early', 30, fixed_start=600, fixed_end=630), activity('late', 30, fixed_start=800, fixed_end=830),
               activity('early-alt', 30, satisfies_items=['early'])]
    needs = [dict(need_id=name, meal=name, date=DAY, window_start=start, window_end=start + 90, stay_min=30)
             for name, start in [('lunch', 660), ('dinner', 840)]]
    request = problem(options, meal_needs=needs, priorities={'early': 'want'})
    original, expected = selection_scores(request, False)
    trimmed, actual = selection_scores(request, True)
    assert trimmed < original and actual == expected
    assert (2, 3) not in trimmed and (3, 2) not in trimmed
    assert (2, 4) in trimmed and (5, 6) in trimmed and (6, 5) not in trimmed
    assert (5, 7) not in trimmed and (7, 5) not in trimmed
    assert (True, False, True, True, True, False) in actual


def test_travel_bound_keeps_exact_connection_and_relaxed_must_alternatives():
    options = [activity('first', 30, fixed_start=600, fixed_end=630),
               activity('exact', 30, fixed_start=650, fixed_end=680, loc_id='away', satisfies_items=['first']),
               activity('early', 30, fixed_start=649, fixed_end=679, loc_id='away')]
    transfers = [dict(from_loc=left, to_loc=right, minutes=20, mode='taxi', source_ref={})
                 for left, right in [('here', 'away'), ('away', 'here')]]
    request = problem(options, transfers=transfers)
    original, expected = selection_scores(request, False)
    trimmed, actual = selection_scores(request, True)
    assert (2, 3) in trimmed and (2, 4) in original - trimmed
    assert actual == expected and (True, True, False) in actual


def test_stage_with_feasible_incumbent_continues_to_route(monkeypatch):
    original = Stages.run

    def feasible_first(stages, objective, **kwargs):
        solver, status = original(stages, objective, **kwargs)
        if stages.first is None:
            assert status == cp_model.OPTIMAL
            return solver, cp_model.FEASIBLE
        return solver, status

    monkeypatch.setattr(Stages, 'run', feasible_first)
    result = solve(problem())
    pace, route = result.stage_report[:2]
    assert (result.stop_reason, pace.name, pace.status, route.name, route.status) == (
        'time_limit_feasible', 'pace_cost', 'feasible', 'route_cost', 'optimal')
    assert pace.value == route.value == 0
    assert 0 < pace.seconds < pace.budget_seconds <= 2


def test_feasible_preference_score_is_fixed_before_later_search(monkeypatch):
    request = problem([activity('visit', 30)])
    request.interests[0].timing = InterestTiming(start=700, end=730)
    original = Stages.search
    later_preference_scores = []

    def stop_after_witness(stages, model, deadline, **options):
        hits = sum(stages.model.timing_hits)
        if stages.first is None:
            trial = model.clone()
            trial.add(hits == 0)
            solver, status = original(stages, trial, deadline, **options)
            assert status == cp_model.OPTIMAL
            return solver, cp_model.FEASIBLE
        assert stages.preference_guards
        solver, status = original(stages, model, deadline, **options)
        later_preference_scores.append(solver.value(hits))
        return solver, status

    monkeypatch.setattr(Stages, 'search', stop_after_witness)
    result = solve(request)
    assert result.stop_reason == 'time_limit_feasible'
    assert [(stage.name, stage.status, stage.value) for stage in result.stage_report[:2]] == [
        ('stated_preferences', 'feasible', 0), ('route_cost', 'optimal', 0)]
    assert later_preference_scores and set(later_preference_scores) == {0}


def test_expired_budget_preserves_unvisited_stages(monkeypatch):
    original = Stages.run

    def expire(stages, objective, **kwargs):
        result = original(stages, objective, **kwargs)
        stages.stage_deadline = stages.deadline = monotonic() - 1
        return result

    monkeypatch.setattr(Stages, 'run', expire)
    result = solve(problem())
    assert result.stop_reason == 'time_limit_feasible'
    first, *skipped = result.stage_report
    assert first.status == 'optimal' and first.value == 0
    assert skipped and all(row.status == 'skipped' and row.value is None and row.seconds == 0 for row in skipped)


def test_short_caller_budget_leaves_search_time(monkeypatch):
    model = Model(problem(budget={'workers': 1, 'max_seconds': 0.1}))
    model.dense = True
    model.activities()
    model.route()
    monkeypatch.setattr('bianliang.planner.scoring.monotonic', lambda: 0.)
    stages = Stages(model, 0.)
    stages.begin('pace_cost')
    assert 0 < stages.stage_deadline < 0.1


def test_infeasible_seed_neighborhood_cannot_prove_global_conflict():
    model = Model(problem([activity('far', kind='food', loc_id='unreachable'),
                           activity('near', kind='food', item_id='far', satisfies_items=['far'])]))
    model.dense = True
    model.activities()
    model.route()
    stages = Stages(model, monotonic())
    assert stages.neighborhood == [model.intervals['near'].present]
    solver, status = stages.run(0)
    assert status == cp_model.OPTIMAL and solver.boolean_value(model.intervals['near'].present)


def test_first_slice_without_incumbent_uses_remaining_budget_for_feasibility(monkeypatch):
    model = Model(problem())
    model.dense = True
    model.activities()
    model.route()
    stages = Stages(model, monotonic())
    original = stages.search
    attempts = []

    def limited_search(model, deadline, **options):
        attempts.append(options.get('work'))
        if options.get('first_solution'):
            return original(model, deadline, **options)
        return cp_model.CpSolver(), cp_model.UNKNOWN

    monkeypatch.setattr(stages, 'search', limited_search)
    assert stages.preferences_and_meals() in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    assert attempts[0] < attempts[1] <= problem().budget.max_seconds
    assert stages.best.boolean_value(model.intervals['first'].present)


def test_search_work_quota_is_independent_of_wall_clock(monkeypatch):
    model = Model(problem())
    model.dense = True
    model.activities()
    model.route()
    observed = []
    for elapsed in (0.02, 0.5):
        monkeypatch.setattr('bianliang.planner.scoring.monotonic', lambda: elapsed)
        stages = Stages(model, 0.)
        stages.begin('pace_cost')
        solver, status = stages.search(model.cp, stages.stage_deadline)
        assert status == cp_model.OPTIMAL and solver.parameters.num_search_workers == 1
        observed.append((solver.parameters.max_time_in_seconds, solver.parameters.max_deterministic_time))
    assert observed[0][0] > observed[1][0] and observed[0][1] == observed[1][1]


def test_wall_interruption_returns_the_complete_incumbent(monkeypatch):
    original = Stages.search

    def interrupt(stages, model, deadline, **kwargs):
        solver, status = original(stages, model, deadline, **kwargs)
        assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        stages.mark_wall_limit()
        return solver, cp_model.FEASIBLE

    monkeypatch.setattr(Stages, 'search', interrupt)
    result = solve(problem())
    assert result.stop_reason == 'time_limit_feasible'
    assert [row.activity_id for row in result.schedule] == ['first']
    assert any(row.wall_limit_reached for row in result.stage_report)


def test_wall_before_first_solution_reports_no_schedule(monkeypatch):
    original = Stages.search

    def interrupt(stages, model, deadline, **kwargs):
        stages.safety_deadline = 0
        return original(stages, model, deadline, **kwargs)

    monkeypatch.setattr(Stages, 'search', interrupt)
    result = solve(problem())
    assert result.status == 'not_found_yet' and result.schedule is None
    assert any(row.wall_limit_reached for row in result.stage_report)


def test_wall_with_worse_sparse_solution_retains_better_incumbent(monkeypatch):
    original = Stages.search

    def interrupt(stages, model, deadline, **kwargs):
        if stages.active_stage != 'route_cost':
            return original(stages, model, deadline, **kwargs)
        trial = model.clone()
        trial.add(stages.cost > stages.best.value(stages.cost))
        solver, status = original(stages, trial, deadline, **kwargs)
        assert status == cp_model.OPTIMAL
        stages.mark_wall_limit()
        return solver, cp_model.FEASIBLE

    monkeypatch.setattr(Stages, 'search', interrupt)
    result = solve(problem())
    route = next(stage for stage in result.stage_report if stage.name == 'route_cost')
    assert route.value == 0 and route.retained_incumbent and route.wall_limit_reached
    assert result.schedule[0].start == 540
