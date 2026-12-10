"""轻松节奏默认休息：两段 30 分钟不连着歇，打平时排一整段 60 分钟（总纲第 2、5 节）。"""
from ortools.sat.python import cp_model

from bianliang.planner.scoring import Stages
from bianliang.planner.solver import build_model, solve
from tests.test_planner import activity, problem


def relaxed_day(*activities):
    return problem(list(activities), pace='relaxed', default_rest=True)


def rests(result):
    return [(row.activity_id.rsplit(':', 1)[1], row.start, row.end) for row in result.schedule if row.activity_id.startswith('rest:')]


def test_split_rest_only_when_whole_does_not_fit_and_never_back_to_back():
    # 两个固定活动之间、之后各只空 40 分钟，放不下一整段，只能各歇 30 分钟。
    result = solve(relaxed_day(activity('a', 180, earliest_start=540, latest_end=720),
                               activity('b', 220, earliest_start=760, latest_end=980)))
    assert result.status == 'feasible'
    pieces = rests(result)
    assert [piece for piece, _, _ in pieces] == ['1', '2']
    assert pieces[0][2] <= 760 and pieces[1][1] >= 980


def test_whole_rest_preferred_when_split_scores_the_same():
    # 三站分别固定在 12、14、16 点，拆成两段（13 点、15 点各歇 30 分钟）与一整段在前 14 层同分
    # （路程层都是 21000）：选一整段。
    result = solve(relaxed_day(activity('a', 60, earliest_start=720, latest_end=780),
                               activity('b', 60, earliest_start=840, latest_end=900),
                               activity('c', 60, earliest_start=960, latest_end=1020)))
    assert result.status == 'feasible'
    assert [piece for piece, _, _ in rests(result)] == ['0']
    assert next(row.value for row in result.stage_report if row.name == 'route_cost') == 21000
    stages = {row.name: row for row in result.stage_report}
    assert (stages['rest_pieces'].value, stages['rest_pieces'].status) == (0, 'optimal')


def test_two_halves_cannot_follow_the_same_stop():
    # 只有一站可接休息时，硬要拆成两段就排不出：同一站连着歇只能是一整段。
    model = build_model(relaxed_day(activity('a', 180, earliest_start=540, latest_end=720)))
    first, second = model.split_rests[model.problem.day.date]
    model.cp.add(model.intervals[first].present == 1)
    assert cp_model.CpSolver().solve(model.cp) == cp_model.INFEASIBLE


def test_rest_pieces_already_at_zero_is_not_solved_again(monkeypatch):
    # 进入第 15 层时已是一整段：直接记为最优，不再花剩余工作量（用完时也不会降成“可行”）。
    solved = []
    original = Stages.run

    def spy(stages, *args, **kwargs):
        solved.append(stages.active_stage)
        return original(stages, *args, **kwargs)

    monkeypatch.setattr(Stages, 'run', spy)
    result = solve(relaxed_day(activity('a', 60, earliest_start=720, latest_end=780),
                               activity('b', 60, earliest_start=840, latest_end=900)))
    stages = {row.name: row for row in result.stage_report}
    assert (stages['rest_pieces'].value, stages['rest_pieces'].status) == (0, 'optimal')
    assert 'rest_pieces' not in solved


def test_rest_pieces_at_zero_stays_optimal_when_time_runs_out(monkeypatch):
    # 进入第 15 层时墙钟刚好用完：当前已是一整段，仍记为最优，整份结果不降成“限时可行”。
    original = Stages.begin

    def expire(stages, name):
        started = original(stages, name)
        if name == 'rest_pieces':
            stages.stage_deadline = started
        return started

    monkeypatch.setattr(Stages, 'begin', expire)
    result = solve(relaxed_day(activity('a', 60, earliest_start=720, latest_end=780),
                               activity('b', 60, earliest_start=840, latest_end=900)))
    stages = {row.name: row for row in result.stage_report}
    assert (stages['rest_pieces'].value, stages['rest_pieces'].status) == (0, 'optimal')
    assert result.stop_reason == 'optimal'
