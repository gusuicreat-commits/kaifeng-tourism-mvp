from unittest.mock import patch

import pytest

from bianliang.planner import money
from bianliang.planner.solver import solve
from scripts.s29_compare import make_case


@pytest.mark.parametrize("index", [0, 1, 3, 5, 7, 9, 15, 30, 51])
def test_cheaper_daily_tables_match_constrained_cp_for_frozen_transports(index):
    problem = make_case(index)
    primary = solve(problem)
    assert primary.status == "feasible"
    choices = {}
    for leg in problem.transfers:
        fast = {**leg.model_dump(mode="json"), "full_price_minor": leg.known_cost_minor}
        slow = {**fast, "mode": "walk", "minutes": leg.minutes + 8, "known_cost_minor": 0, "full_price_minor": 0}
        choices.setdefault(leg.date, {})[leg.from_loc, leg.to_loc] = [fast, slow]

    certified = []
    original = money.pattern_solution

    def observe(stages, **kwargs):
        result = original(stages, **kwargs)
        certified.append(result is not None)
        return result

    with patch.object(money, "pattern_solution", observe):
        candidate, _ = money.money_solution(problem, primary, choices, None, budget_seconds=12)
    with patch.object(money, "pattern_solution", return_value=None):
        reference, _ = money.money_solution(problem, primary, choices, None, budget_seconds=12)

    if index == 1:
        assert certified == [True]
    assert [(s.name, s.value, s.status) for s in candidate.stage_report] == [
        (s.name, s.value, s.status) for s in reference.stage_report]
    assert candidate.stop_reason == reference.stop_reason == "optimal"
    def items(result):
        selected = {row.activity_id for row in result.schedule}
        return {item for row in problem.activities if row.activity_id in selected for item in row.satisfies_items}
    assert items(primary) == items(candidate) == items(reference)
