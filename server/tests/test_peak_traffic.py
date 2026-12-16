"""总纲第 4 节 PK1：出发时刻、逐层评分、复核和行程腿使用同一份高峰余量。"""
from copy import deepcopy
from time import monotonic
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from bianliang.arrange.feasibility import TRANSFER_MARGIN, Feasibility
from bianliang.itinerary.view import projected_delays
from bianliang.planner import money
from bianliang.planner.contract import Transfer
from bianliang.planner.day_patterns import day_table, prepare_day
from bianliang.planner.solver import solve
from bianliang.planner.traffic import peak_extra
from bianliang.planning.prepare import Preparation
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import review
from bianliang.planning.timing_notices import return_bound
from bianliang.planning.tradeoffs import quoted_modes
from bianliang.planning.transfers import Estimate, FixtureTransferProvider, peak_extra_minutes, transfer_blocks_insertion
from bianliang.planning.weather_rules import prefer_taxi
from scripts.s29_compare import compare_input
from tests.planning_helpers import DAY, at, document
from tests.test_planner import activity, problem
from tests.test_planning_transfers import point


@pytest.mark.parametrize("mode, minutes, ref, expected", [
    ("taxi", 20, {"taxi_wait_min": 5}, 8), ("taxi", 20, {}, 8), ("taxi", 20, {"taxi_wait_min": 8}, 6),
    ("drive", 15, {"taxi_wait_min": 5}, 8), ("walk", 20, {}, 0), ("transit", 20, {}, 0),
    ("open_endpoint", 0, {}, 0), ("taxi", 5, {}, 0), ("taxi", 3, {}, 0),
])
def test_only_road_minutes_get_extra_time(mode, minutes, ref, expected):
    assert peak_extra_minutes(mode, minutes, ref) == expected


def test_peak_boundaries_and_nondecreasing_arrival():
    assert [peak_extra(8, minute) for minute in (1019, 1020, 1135, 1140)] == [0, 8, 5, 0]
    for maximum in (0, 8, 170):
        arrivals = [minute + peak_extra(maximum, minute) for minute in range(1441)]
        assert arrivals == sorted(arrivals)


def taxi(origin, destination):
    return dict(from_loc=origin, to_loc=destination, date=DAY, mode="taxi", minutes=20, peak_extra_min=8,
                source_ref={"taxi_wait_min": 5}, walking_m=0)


def trip(departure=1050, *, rest=0, first_leg=False, closing=1260):
    start = departure if first_leg else departure - 30
    rows = [] if first_leg else [activity("a", 30, earliest_start=start, latest_end=departure)]
    rows.append(activity("b", 30, loc_id="there", earliest_start=departure, latest_end=closing))
    rests = [dict(rest_id="rest", window_start=departure, window_end=departure + rest, duration_min=rest)] if rest else []
    base = point("here", 0)
    return problem(rows, day=dict(date=DAY, start=base, end=base, window_start=start, window_end=closing),
                   transfers=[taxi("here", "there"), taxi("there", "here")], rests=rests)


def snapshot(request):
    data = request.model_dump(mode="json")
    return dict(planner_input=data, date=str(DAY), days=[data["day"]], activities=data["activities"], rests=data["rests"],
                transfers=data["transfers"], document=document(transport_modes=["taxi", "walk"]), facts={}, locations={},
                entries=[dict(item_id=i.item_id, interest_group=i.group, priority=i.priority) for i in request.interests],
                participating_groups=request.participating_groups, activity_details={a.activity_id: {"title": a.activity_id}
                                                                                  for a in request.activities})


@pytest.mark.parametrize("departure, rest, first_leg, arrival", [
    (1050, 0, False, 1078), (990, 0, False, 1010), (1135, 0, False, 1160), (1140, 0, False, 1160),
    (990, 60, False, 1078), (990, 60, True, 1078), (1110, 30, False, 1160), (1050, 0, True, 1078),
])
def test_depart_after_previous_stop_or_rest(departure, rest, first_leg, arrival):
    request = trip(departure, rest=rest, first_leg=first_leg)
    result = solve(request)
    assert result.status == "feasible"
    assert result.schedule[-1].start == arrival
    assert review(snapshot(request), result.schedule)["confirmable"]
    # 原分钟共 40，余量只算一次空闲，不算出门前空档或返程路程分。
    route = next(s.value for s in result.stage_report if s.name == "route_cost")
    assert route == 4000 + (arrival - departure - rest - 20) * 50


def test_old_frozen_taxi_stays_unchanged_and_zero_is_omitted():
    request = trip()
    originals = [leg.model_dump(exclude={"peak_extra_min"}) for leg in request.transfers]
    request.transfers = [Transfer(**row) for row in originals]
    assert [leg.model_dump() for leg in request.transfers] == originals
    with pytest.raises(ValidationError):
        Transfer(**originals[0], peak_extra_min=-1)
    result = solve(request)
    assert result.schedule[-1].start == 1070
    frozen = snapshot(request)
    assert review(frozen, result.schedule)["confirmable"]
    assert [leg["estimate"] for leg in candidate_days(frozen, result.schedule)[0]["transfers"]] == frozen["transfers"]


def test_review_and_solver_check_both_legs_including_the_return():
    request = trip(closing=1136)
    rows = solve(request).schedule
    assert rows[-1].end == 1108
    assert review(snapshot(request), rows)["confirmable"]
    early = [rows[0], rows[1].model_copy(update={"start": 1077, "end": 1107})]
    assert [i["code"] for i in review(snapshot(request), early)["issues"]] == ["transfer_interval"]
    request.day.window_end -= 1
    assert [i["code"] for i in review(snapshot(request), rows)["issues"]] == ["end_transfer"]
    assert solve(request).status == "proven_conflict"


def test_leg_estimates_include_actual_extra_after_rest_without_modifying_snapshot():
    request = trip(990, rest=60)
    frozen = snapshot(request)
    original = deepcopy(frozen)
    day, = candidate_days(frozen, solve(request).schedule)
    assert [(leg["estimate"]["minutes"], leg["estimate"]["peak_added_min"]) for leg in day["transfers"]] == [(28, 8), (28, 8)]
    assert day["transfers"][0]["from_activity_id"] == "a"
    assert frozen == original
    request = trip(1135, first_leg=True)
    day, = candidate_days(snapshot(request), solve(request).schedule)
    first, back = [leg["estimate"] for leg in day["transfers"]]
    assert (first["minutes"], first["peak_added_min"]) == (25, 5)
    assert back["minutes"] == 20 and "peak_added_min" not in back


def test_return_departs_after_last_rest():
    request = trip(940, rest=60, first_leg=True, closing=1078)
    request.activities[0].latest_end = 990
    request.rests[0].window_start, request.rests[0].window_end = 990, 1050
    rows = solve(request).schedule
    assert rows[-1].activity_id == "rest"
    frozen = snapshot(request)
    first, back = candidate_days(frozen, rows)[0]["transfers"]
    assert "peak_added_min" not in first["estimate"] and back["estimate"]["minutes"] == 28
    assert review(frozen, rows)["confirmable"]
    request.day.window_end = 1077
    assert [i["code"] for i in review(snapshot(request), rows)["issues"]] == ["end_transfer"]
    assert solve(request).status == "proven_conflict"


def dinner_trip():
    # 一份晚餐，补齐到实际启用 S29 的稠密门槛。其余门店都在出发前关门。
    base = point("here", 0)
    dinner = activity("dinner", 30, kind="food", loc_id="there", earliest_start=1050, latest_end=1140,
                      satisfies_meals=["meal"], dining={"vendor_id": "shop"})
    closed = [dict(dinner, activity_id=f"closed-{n}", earliest_start=0, latest_end=90) for n in range(63)]
    return problem([dinner, *closed], day=dict(date=DAY, start=base, end=base, window_start=1050, window_end=1136),
                   meal_needs=[dict(need_id="meal", date=DAY, meal="dinner", window_start=1020, window_end=1140, stay_min=30)],
                   interests=[dict(item_id="dinner", item_type="vendor", group="eat", priority="must")],
                   participating_groups=["eat"], transfers=[taxi("here", "there"), taxi("there", "here")])


@pytest.mark.parametrize("with_previous", [False, True])
def test_daily_and_general_solver_match_peak_times_and_scores(with_previous):
    request = dinner_trip()
    bits = {"dinner": 1}
    if with_previous:
        previous = problem([activity("a", 30, earliest_start=1020, latest_end=1050)])
        request.day.window_start = 1020
        request.activities.extend(previous.activities)
        request.interests.extend(previous.interests)
        request.participating_groups.append("play")
        bits["a"] = 2
    exact, actual, reference = compare_input(request)
    assert exact and actual.schedule == reference.schedule
    assert actual.schedule[-1].start == 1078
    assert next(s.value for s in actual.stage_report if s.name == "route_cost") == 4400
    request.day.window_end -= 1
    day = prepare_day(request, request.day, bits)
    assert sum(bits.values()) not in day_table(day, monotonic() + 5)
    exact, actual, _ = compare_input(request)
    assert not exact and actual.status == "proven_conflict"


@pytest.mark.parametrize("mode, minutes, extra, fare", [("walk", 23, 0, 0), ("drive", 18, 9, 1000)])
def test_savings_switches_peak_with_the_mode_in_both_solvers(mode, minutes, extra, fare):
    request = dinner_trip()
    for leg in request.transfers:
        leg.known_cost_minor = 2500
        leg.source_ref.update(cost=dict(unit="vehicle", known=True, amount_minor=2500),
                              modes={mode: dict(minutes=minutes, source_ref=mode, distance_m=900,
                                                cost=dict(unit="vehicle", known=True, amount_minor=fare))})
    frozen = snapshot(request)
    frozen["document"] = document(transport_modes=["taxi", mode])
    choices = quoted_modes(frozen, request, False)
    for options in choices[DAY].values():
        assert [(o["mode"], o["peak_extra_min"]) for o in options] == [("taxi", 8), (mode, extra)]
    primary = solve(request)
    original = money.pattern_solution

    def certified(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result is not None
        return result

    with patch.object(money, "pattern_solution", side_effect=certified) as daily:
        alternative, modes = money.money_solution(request, primary, choices, None, budget_seconds=5)
        assert daily.called
    with patch.object(money, "pattern_solution", return_value=None):
        reference, other_modes = money.money_solution(request, primary, choices, None, budget_seconds=5)
    assert modes == other_modes == {(DAY, ("here", "there")): 1, (DAY, ("there", "here")): 1}
    assert alternative.schedule == reference.schedule
    assert alternative.schedule[0].start == 1050 + minutes + extra
    expected = [2 * fare, 200 * minutes + 50 * extra]
    assert [s.value for s in alternative.stage_report] == [s.value for s in reference.stage_report] == expected


def test_preparation_rain_and_arrange_use_the_quoted_road_time():
    a, b = point("a", 0), point("b", 1000)
    provider = FixtureTransferProvider({("a", "b"): Estimate(20, "taxi", {"taxi_wait_min": 5})})
    doc = document(transport_modes=["taxi"])
    prep = Preparation("test", [], doc, [], DAY, {}, provider)
    prep.locations = {"a": a, "b": b}
    prep.transfer_estimates(a, b)
    assert prep.transfers[0].peak_extra_min == 8
    leg = dict(mode="walk", walking_m=800, minutes=22,
               source_ref={"modes": {"taxi": {"minutes": 15, "source_ref": "rain"}}})
    assert prefer_taxi(leg) and (leg["minutes"], leg["peak_extra_min"]) == (20, 8)
    checker = Feasibility({}, doc, DAY, provider, [])
    assert checker.travel(a, b, 1019) == 20 + TRANSFER_MARGIN
    assert checker.travel(a, b, 1020) == 28 + TRANSFER_MARGIN


def test_delay_projection_replaces_planned_extra_when_departure_moves_out_of_peak():
    request = trip(1135)
    day, = candidate_days(snapshot(request), solve(request).schedule)
    now = at("19:12")
    # 19:12 出发 + 20 分钟，较原来 19:20 晚 12 分钟（按 5 分钟取整）。
    assert projected_delays(day, {"a": {"state": "completed", "at": now}}, now) == {"b": 10}


def test_timing_and_missing_route_notices_respect_the_peak_return():
    request = trip(1050, first_leg=True)
    frozen = snapshot(request)
    option = frozen["activities"][0]
    option["date"] = str(DAY)
    assert return_bound(frozen, frozen["days"][0], [option], {}, 1050, 1050) == 1108
    frozen["gaps"] = [dict(date=str(DAY), field="transfer", requirement="advisory", from_loc="here", to_loc="there")]
    frozen["transfers"] = frozen["transfers"][1:]
    frozen["days"][0]["window_end"] = 1107
    assert not transfer_blocks_insertion(frozen, [], "b")
    frozen["days"][0]["window_end"] = 1108
    assert transfer_blocks_insertion(frozen, [], "b")


def test_missing_route_check_keeps_the_gap_before_a_rest_on_peak_days():
    rows = [activity("a", 60, earliest_start=900, latest_end=960),
            activity("b", 10, loc_id="there", earliest_start=960, latest_end=1015)]
    base = point("here", 0)
    request = problem(rows, day=dict(date=DAY, start=base, end=base, window_start=900, window_end=1260),
                      transfers=[taxi("here", "there"), taxi("there", "here")],
                      rests=[dict(rest_id="rest", window_start=1020, window_end=1050, duration_min=30)])
    frozen = snapshot(request)
    frozen["gaps"] = [dict(date=str(DAY), field="transfer", requirement="advisory", from_loc="here", to_loc="there")]
    frozen["transfers"] = frozen["transfers"][1:]
    for row in frozen["activities"]:
        row["date"] = str(DAY)
    Row = type("Row", (), {})
    schedule = []
    for identity, start, end in (("a", 900, 960), ("rest", 1020, 1050)):
        row = Row()
        row.activity_id, row.start, row.end = identity, start, end
        schedule.append(row)
    # 16:00 离开 a、17:00 才休息：b 能插进休息前的空档，没排上是缺路程资料，不是时间不够。
    assert transfer_blocks_insertion(frozen, schedule, "b")


def test_missing_route_check_rests_in_place_after_the_inserted_stop():
    rows = [activity("a", 60, earliest_start=930, latest_end=990),
            activity("b", 20, loc_id="there", earliest_start=1000, latest_end=1020)]
    base = point("here", 0)
    request = problem(rows, day=dict(date=DAY, start=base, end=base, window_start=930, window_end=1260),
                      transfers=[taxi("here", "there"), taxi("there", "here")],
                      rests=[dict(rest_id="rest", window_start=1020, window_end=1050, duration_min=30)])
    frozen = snapshot(request)
    frozen["gaps"] = [dict(date=str(DAY), field="transfer", requirement="advisory", from_loc="here", to_loc="there")]
    frozen["transfers"] = frozen["transfers"][1:]
    for row in frozen["activities"]:
        row["date"] = str(DAY)
    Row = type("Row", (), {})
    schedule = []
    for identity, start, end in (("a", 930, 990), ("rest", 1020, 1050)):
        row = Row()
        row.activity_id, row.start, row.end = identity, start, end
        schedule.append(row)
    # b 17:00 结束后就地休息，不用赶回 a；没排上是缺路程资料。
    assert transfer_blocks_insertion(frozen, schedule, "b")


def test_missing_route_check_still_needs_the_way_on_after_the_rest():
    rows = [activity("a", 60, earliest_start=900, latest_end=960),
            activity("b", 20, loc_id="there", earliest_start=1000, latest_end=1020),
            activity("c", 30, earliest_start=1080, latest_end=1110)]
    base = point("here", 0)
    request = problem(rows, day=dict(date=DAY, start=base, end=base, window_start=900, window_end=1260),
                      transfers=[taxi("here", "there"), taxi("there", "here")],
                      rests=[dict(rest_id="rest", window_start=1020, window_end=1050, duration_min=30)])
    frozen = snapshot(request)
    frozen["gaps"] = [dict(date=str(DAY), field="transfer", requirement="advisory", from_loc="there", to_loc="here")]
    frozen["transfers"] = frozen["transfers"][:1]
    for row in frozen["activities"]:
        row["date"] = str(DAY)
    Row = type("Row", (), {})
    schedule = []
    for identity, start, end in (("a", 900, 960), ("rest", 1020, 1050), ("c", 1080, 1110)):
        row = Row()
        row.activity_id, row.start, row.end = identity, start, end
        schedule.append(row)
    # 16:00 离开 a，打车到 b（17:00 前玩完）就地休息到 17:30，再回来赶 18:00 的 c；只缺 b 回来的路。
    assert transfer_blocks_insertion(frozen, schedule, "b")
