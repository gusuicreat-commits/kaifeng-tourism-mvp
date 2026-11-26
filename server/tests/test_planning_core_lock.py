"""规划核心锁（总纲 docs/PLANNING_RULES.md 第 0 节）。

这里失败 = “怎么排行程”的结果变了。不要改这个测试或基线文件来让它通过：
先改总纲并经用户同意，再按 scripts/core_lock.py 的说明重录。
"""
import json

import pytest

from scripts import core_lock

GOLDEN = json.loads(core_lock.GOLDEN.read_text())
CASES = {name: (problem, with_money) for name, problem, with_money in core_lock.cases()}


def test_rules_and_constants_match_the_master_doc():
    assert core_lock.rules() == GOLDEN["rules"], "规划常量或层序变了：先改总纲并经用户同意"


def test_case_list_is_complete():
    assert set(CASES) == set(GOLDEN["cases"])


@pytest.mark.parametrize("name", sorted(GOLDEN["cases"]))
def test_planning_outcome_is_unchanged(name):
    problem, with_money = CASES[name]
    actual = core_lock.run_case(problem, with_money)
    expected = GOLDEN["cases"][name]
    names = [stage[0] for stage in actual["stages"]]
    if actual["status"] == "feasible":
        positions = [core_lock.layer_position(stage) for stage in names]
        assert positions == sorted(positions), f"层序与总纲第 5 节不符：{names}"
    assert actual == expected, f"{name}：排程结果与核心基线不同"
