from types import SimpleNamespace

from scripts import p2_detours


def test_counterfactuals_only_disable_requested_objectives(monkeypatch):
    scoring = p2_detours.scoring
    original = scoring.POLICY
    stages = SimpleNamespace(vendor_groups=[{"same_vendor": {"lunch", "dinner"}}])
    problem = p2_detours.PlannerInput.model_construct()
    monkeypatch.setattr(scoring.Stages, "stage_names", lambda _: [
        "meal_count", "heavy_meal_repeats", "avoid_duplicate_meals", "light_meal_repeats", "route_cost"])
    monkeypatch.setattr(scoring, "pattern_solution", lambda _: "certified")

    def inspect(problem):
        assert problem.budget.workers == 1
        return (scoring.Stages.stage_names(stages), scoring.pattern_solution(stages),
                scoring.POLICY.meal_rank_step_min, scoring.POLICY.in_park_meal_penalty_min)

    monkeypatch.setattr(p2_detours, "solve", inspect)
    normal, baseline_pattern, rank, park = p2_detours.solve_variant(problem, "A")
    without_repeat = [name for name in normal if name not in p2_detours.REPEAT_LAYERS]
    assert p2_detours.solve_variant(problem, "B") == (without_repeat, None, rank, park)
    assert p2_detours.solve_variant(problem, "C") == (normal, baseline_pattern, 0, park)
    assert p2_detours.solve_variant(problem, "D") == (normal, baseline_pattern, rank, 0)
    assert p2_detours.solve_variant(problem, "BCD") == (without_repeat, None, 0, 0)
    assert scoring.POLICY is original
    assert p2_detours.solve_variant(problem, "A") == (normal, baseline_pattern, rank, park)


def test_route_readout_separates_walking_riding_and_waiting():
    activities = [{"activity_id": "first", "kind": "visit", "start": 550, "end": 600},
                  {"activity_id": "rest", "kind": "rest", "start": 610, "end": 640},
                  {"activity_id": "second", "kind": "visit", "start": 660, "end": 700}]
    transfers = [{"from_activity_id": None, "to_activity_id": "first", "estimate": {"mode": "taxi", "minutes": 15}},
                 {"from_activity_id": "first", "to_activity_id": "second",
                  "estimate": {"mode": "walk", "minutes": 8, "walking_m": 600}},
                 {"from_activity_id": "second", "to_activity_id": None, "estimate": {"mode": "taxi", "minutes": 12}}]
    result = p2_detours.route_metrics([{"activities": activities, "transfers": transfers}])
    assert result["ride_min"] == 17
    assert result["travel_min"] == 35
    assert result["walking_m"] == 600
    assert result["wait_min"] == 32
    assert result["interstop_wait_min"] == 22
    assert result["taxi_wait_min"] == 10


def test_pair_filter_requires_every_layer_and_every_control_to_be_optimal():
    optimal = {"stop_reason": "optimal", "metrics": {"missing_legs": 0},
               "stages": {"route_cost": {"status": "optimal"}}}
    row = {"runs": {key: optimal for key in "ABCD"}}
    assert p2_detours.paired(row)
    row["runs"]["D"] = {**optimal, "stages": {"route_cost": {"status": "feasible"}}}
    assert not p2_detours.paired(row)
    del row["runs"]["D"]
    assert not p2_detours.paired(row)
    assert p2_detours.distribution([-8, 0, 0, 5, 15]) == [1, 2, 2, "0 / 15 / 15", "10 / 15 / 15"]


def test_unknown_meal_identity_is_not_reported_as_no_repeat(monkeypatch):
    def coverage(*args):
        return [{"date": "2026-11-22", "meal": "lunch", "activity_ids": ["vendor"]},
                {"date": "2026-11-22", "meal": "dinner", "activity_ids": ["park"]}]

    monkeypatch.setattr(p2_detours, "meal_coverage", coverage)
    scheduled = {"origin": "system", "kind": "meal", "start": 660, "end": 720}
    days = [{"activities": [
        {**scheduled, "activity_id": "vendor", "title": "Vendor", "dining": {"vendor_id": "vendor"}},
        {**scheduled, "activity_id": "park", "title": "Park", "parent_activity_id": "visit"},
    ]}]
    vendor, park = p2_detours.meal_records({"planner_input": {}}, SimpleNamespace(schedule=[], meal_reasons={}), days)["selected"]
    assert vendor["same_vendor"] is False and vendor["same_dish"] is None
    assert park["vendor"] is None and park["same_vendor"] is None and park["same_dish"] is None
