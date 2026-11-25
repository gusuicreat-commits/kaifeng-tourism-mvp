import ast
import subprocess
import sys
from pathlib import Path

import pytest
from ortools.sat.python import cp_model
from pydantic import ValidationError

from bianliang.planner.contract import Activity, PlannerInput, PlannerResult
from bianliang.planner.policy import ENGINE_VERSION, POLICY, ranked_key
from bianliang.planner.solver import solve


def activity(identity, duration=60, **kwargs):
    return {"activity_id": identity, "kind": "visit", "item_id": identity, "satisfies_items": [identity],
            "loc_id": "here", "earliest_start": 540, "latest_end": 1020, "duration_min": duration,
            "origin": "basket", **kwargs}


def problem(activities=None, *, priorities=None, **kwargs):
    activities = [activity("first")] if activities is None else activities
    items = list(dict.fromkeys(item for a in activities for item in a["satisfies_items"]))
    values = {
        "input_snapshot_id": "fixture-snapshot", "policy_version": POLICY.policy_version,
        "budget": {"max_seconds": 2, "workers": 1},
        "day": {"date": "2026-11-17", "window_start": 540, "window_end": 1020,
                "start": {"loc_id": "here", "place_id": None, "label": "Start"},
                "end": {"loc_id": "here", "place_id": None, "label": "End"}},
        "interests": [{"item_id": item, "item_type": "place", "group": "play", "priority": (priorities or {}).get(item, "must")}
                      for item in items], "activities": activities, "transfers": [], "participating_groups": ["play"], **kwargs,
    }
    return PlannerInput.model_validate(values)


def test_planner_imports_are_isolated_from_application_database_and_api():
    root = Path(__file__).parents[1] / "bianliang/planner"
    allowed = {"__future__", "collections", "dataclasses", "datetime", "time", "typing", "pydantic", "ortools"}
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    assert node.level == 1, (path, node.lineno)
                    continue
                modules = [node.module or ""]
            else:
                continue
            permitted = allowed | ({"numpy"} if path.name == "day_patterns.py" else set())
            assert all(module.split(".")[0] in permitted for module in modules), (path, node.lineno, modules)
            assert not any(module.startswith(("sqlalchemy", "fastapi", "bianliang", "psycopg")) for module in modules)


def test_planner_can_import_with_application_and_database_modules_blocked():
    code = """
import importlib.abc
import sys
class Isolated(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'fastapi', 'sqlalchemy', 'psycopg'}:
            raise ImportError(fullname)
        if fullname.startswith('bianliang.') and not fullname.startswith('bianliang.planner'):
            raise ImportError(fullname)
sys.meta_path.insert(0, Isolated())
from bianliang.planner.contract import PlannerInput, PlannerResult
from bianliang.planner.solver import solve
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], check=True, capture_output=True, text=True)


def test_contract_pydantic_round_trip_and_versions():
    request = problem()
    assert PlannerInput.model_validate_json(request.model_dump_json()) == request
    response = solve(request)
    assert PlannerResult.model_validate_json(response.model_dump_json()) == response
    assert response.contract_version == "1" and response.engine_version == ENGINE_VERSION
    assert response.policy_version == "s19-v2" and response.stop_reason == "optimal"


@pytest.mark.parametrize("change", [
    {"contract_version": "2"}, {"coverage_exceptions": ["play"]}, {"budget": {"max_seconds": 0, "workers": 1}},
    {"activities": [activity("first"), activity("first")]},
    {"activities": [activity("first", parent_activity_id="missing")]},
    {"meal_needs": [{"need_id": "late", "date": "2026-11-17", "meal": "late_night",
                     "window_start": 540, "window_end": 1020, "stay_min": 45}]},
])
def test_contract_rejects_invalid_shapes(change):
    with pytest.raises(ValidationError):
        PlannerInput.model_validate({**problem().model_dump(mode="json"), **change})


def test_unknown_policy_is_unsupported_not_business_conflict():
    result = solve(problem(policy_version="future-policy"))
    assert result.status == "unsupported" and result.conflict is None


def test_all_must_540_minutes_in_480_window_returns_proven_assumption_core():
    result = solve(problem([activity(str(i), 135) for i in range(4)]))
    assert result.status == "proven_conflict" and result.schedule is None
    assert set(result.conflict.involved_items) == {"0", "1", "2", "3"}
    assert result.conflict.explanation_facts["must_min_duration_sum"] == 540
    assert result.conflict.explanation_facts["available_window_min"] == 480
    assert result.conflict.explanation_facts["core_is_minimal"] is False


@pytest.mark.parametrize("engine_status,expected,reason", [
    (cp_model.UNKNOWN, "not_found_yet", "time_limit_no_solution"),
    (cp_model.MODEL_INVALID, "invalid_input", "model_invalid"),
])
def test_solver_status_mapping_never_calls_unknown_a_conflict(monkeypatch, engine_status, expected, reason):
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, model: engine_status)
    result = solve(problem())
    assert result.status == expected and result.stop_reason == reason
    assert result.conflict is result.schedule is None


def test_time_limited_feasible_result_does_not_claim_optimal(monkeypatch):
    original = cp_model.CpSolver.solve

    def feasible(self, model):
        assert original(self, model) == cp_model.OPTIMAL
        return cp_model.FEASIBLE

    monkeypatch.setattr(cp_model.CpSolver, "solve", feasible)
    result = solve(problem())
    assert result.status == "feasible" and result.stop_reason == "time_limit_feasible"


def test_duplicate_options_choose_exactly_one_for_must():
    result = solve(problem([activity("a", item_id="target", satisfies_items=["target"]),
                            activity("b", item_id="target", satisfies_items=["target"])]))
    assert result.status == "feasible" and len(result.schedule) == 1


def test_rank_focus_and_pace_scores_cannot_override_a_must():
    request = problem([activity("required", 450), activity("preferred", 100)], priorities={"preferred": "want"},
                      pace="more", play_eat_focus="play")
    request.interests[1].rank = 1
    result = solve(request)
    assert [row.activity_id for row in result.schedule] == ["required"]
    assert result.interest_reasons["preferred"]["reason"] == "no_feasible_time"


def test_same_rank_same_score_and_rank_one_is_highest():
    request = problem([activity("one"), activity("two"), activity("unset")])
    first, second, unset = request.interests
    first.rank = second.rank = 1
    assert sorted([second, unset, first], key=lambda row: ranked_key(row, "balanced")) == [first, second, unset]


def test_route_includes_start_and_end_transfer_and_missing_arcs_are_unavailable():
    request = problem([activity("a", duration=450, loc_id="there")])
    assert solve(request).status == "proven_conflict"
    request.transfers = []
    request = PlannerInput.model_validate({**request.model_dump(mode="json"), "transfers": [
        {"from_loc": "here", "to_loc": "there", "minutes": 20, "mode": "walk", "source_ref": {"kind": "fixture"}},
        {"from_loc": "there", "to_loc": "here", "minutes": 20, "mode": "walk", "source_ref": {"kind": "fixture"}},
    ]})
    assert solve(request).status == "proven_conflict"
    request.activities[0].duration_min = 440
    assert solve(request).status == "feasible"


def test_rest_inherits_previous_location_and_cannot_erase_transfer_time():
    request = problem([activity("a", 400, loc_id="there")], rests=[
        {"rest_id": "rest", "window_start": 540, "window_end": 1020, "duration_min": 60}],
        transfers=[{"from_loc": source, "to_loc": target, "minutes": 15, "mode": "walk", "source_ref": {"kind": "fixture"}}
                   for source, target in [("here", "there"), ("there", "here")]])
    assert solve(request).status == "proven_conflict"
    request.activities[0].duration_min = 390
    result = solve(request)
    assert result.status == "feasible" and {row.activity_id for row in result.schedule} == {"a", "rest"}
