"""休息就地进行：不算路线上的一站，接在前一站之后（总纲第 10 节）。"""
from pathlib import Path

from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import build_model, solve


def three_day_relaxed():
    """队友实测的三天轻松行程（5 个必去、5 个想去、每天默认休息），把休息当成路线一站时在预算内一份方案都找不到。"""
    path = Path(__file__).parent / 'fixtures' / 'multiday_relaxed' / 'three_day_relaxed.json'
    return PlannerInput.model_validate_json(path.read_bytes())


def test_three_day_relaxed_trip_with_rests_fits_every_meal_and_must(unhurried_planner_clock):
    request = three_day_relaxed()
    first, second = solve(request), solve(request)
    stages = {row.name: row for row in first.stage_report}
    assert first.status == 'feasible'
    assert (stages['meal_count'].value, stages['meal_count'].status) == (2 * len(request.trip_days), 'optimal')
    assert stages['afternoon_rest'].value == 60 * len(request.trip_days)
    activities = {row.activity_id: row for row in request.activities}
    placed = {item for row in first.schedule if row.activity_id in activities for item in activities[row.activity_id].satisfies_items}
    # 想去排不排取决于大行程里没证明最优的节奏比较，会随引擎改动小幅浮动，这里只锁必去。
    assert {row.item_id for row in request.interests if row.priority == 'must'} <= placed
    timing = {'solve_seconds': True, 'stage_report': {'__all__': {'seconds', 'budget_seconds'}}}
    assert first.model_dump(exclude=timing) == second.model_dump(exclude=timing)


def test_rests_are_not_route_stops():
    model = build_model(three_day_relaxed())
    names = {variable.name for variable in model.cp.proto.variables}
    assert any(name.startswith('rest_after:') for name in names)
    assert not any(name.startswith(('rest_location:', 'rest_transfer:')) for name in names)
