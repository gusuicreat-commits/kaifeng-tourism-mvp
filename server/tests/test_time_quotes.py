from datetime import date

import pytest

from bianliang.requirements.errors import InvalidChange
from bianliang.workflow.time_quotes import (
    clock_grounded, quoted_free_periods, quoted_party, retain_quoted_day_windows, retain_quoted_rest, spoken_clocks,
)

PREVIOUS = {"default": {"start": "09:00", "end": "21:30"}, "overrides": {}}


@pytest.mark.parametrize(("quote", "clock"), [
    ("9点", "09:00"), ("九点", "09:00"), ("9:00", "09:00"), ("09:00", "09:00"),
    ("早上九点", "09:00"), ("上午9点", "09:00"), ("下午两点", "14:00"),
    ("晚上8点", "20:00"), ("20点", "20:00"), ("中午12点", "12:00"),
    ("八点半", "08:30"), ("9点半", "09:30"), ("十点一刻", "10:15"),
    ("晚上八点半", "20:30"), ("下午两点十五分", "14:15"),
    ("０９：３０", "09:30"), ("24:00", "24:00"),
    ("晚上12点", "24:00"), ("零点", "24:00"), ("十二点", "24:00"), ("24时", "24:00"),
    ("二十点", "20:00"), ("20:00", "20:00"), ("二十时零五分", "20:05"),
    ("三点三刻", "15:45"), ("三时十分", "15:10"), ("3点05分", "15:05"),
])
def test_normalizes_explicit_clock(quote, clock):
    hour, minute = map(int, clock.split(":"))
    spoken = spoken_clocks(quote, quote)
    assert spoken == {(hour % 12, minute)}
    assert clock_grounded(clock, spoken)


@pytest.mark.parametrize("quote", [
    "玩一天", "早点出发", "晚上回来", "提前两小时出发", "多待半小时", "下周六两人",
    "19:60", "9:000", "19:00:00", "29点", "24点半", "109点", "九十九点",
])
def test_no_explicit_valid_clock(quote):
    assert spoken_clocks(quote, quote) == set()


@pytest.mark.parametrize(("quote", "window"), [
    ("中午一点才出发", {"start": "13:00"}), ("中午两点半出发", {"start": "14:30"}),
    ("傍晚五点半出发", {"start": "17:30"}), ("傍晚6:00开始", {"start": "18:00"}),
    ("下午四点出发，六点前回来", {"start": "16:00", "end": "18:00"}),
    ("晚上九点前回酒店", {"end": "21:00"}), ("早上七点半出门", {"start": "07:30"}),
    ("晚上十二点回来", {"end": "24:00"}), ("十点出门，下午四点前收工", {"start": "10:00", "end": "16:00"}),
    ("两点一刻", {"start": "14:15"}), ("九点出发", {"end": "21:00"}),
    ("09:00–20:00", {"start": "09:00", "end": "20:00"}), ("出发时间：10:00", {"start": "10:00"}),
])
def test_uses_the_models_clock_and_edge(quote, window):
    result, inherited = retain_quoted_day_windows(PREVIOUS, {"default": window}, quote)
    assert result == {"default": PREVIOUS["default"] | window, "overrides": {}}
    assert inherited == [{"date": None, "edge": edge} for edge in PREVIOUS["default"] if edge not in window]


@pytest.mark.parametrize(("quote", "message"), [
    ("9点", "9点半出发"), ("9点", "19点回来"), ("一点", "十一点回来"), ("三点", "三点零五分回来"),
    ("9:00", "19:00回来"), ("9:00", "９：００回来"), ("下午三点", "明天三点"), ("", "十点出发"),
])
def test_clock_cut_out_of_a_longer_expression_is_not_evidence(quote, message):
    assert spoken_clocks(quote, message) == set()


def test_quote_can_omit_period_and_action_and_contain_multiple_clocks():
    assert spoken_clocks("8点", "晚上8点回来") == {(8, 0)}
    assert spoken_clocks("十点、十一点", "第三天十点、十一点都行，十二点要走") == {(10, 0), (11, 0)}


def test_sunday_weekend_free_period_needs_a_trip_span():
    today = date(2026, 12, 13)
    span = {"start_date": str(today), "end_date": str(today)}
    expected = {str(today): {("start", "12:00")}}
    assert quoted_free_periods("周末上午", "周末上午", None, today) == {}
    assert quoted_free_periods("周末上午", "周末上午", span, today) == expected
    assert quoted_free_periods("周日上午", "周日上午", None, today) == expected


def test_free_period_keeps_the_full_date_and_distinguishes_an_explicit_clock():
    span = {"start_date": "2026-12-01", "end_date": "2026-12-02"}
    today = date(2026, 11, 30)
    assert quoted_free_periods("上午", "明天上午", span, today) == {"2026-12-01": {("start", "12:00")}}
    assert quoted_free_periods("1日上午", "21日上午", span, today) == {}
    assert quoted_free_periods("明天晚上六点回来", "明天晚上六点回来", span, today) == {}


@pytest.mark.parametrize(("reference", "day"), [
    ("今天", "2026-12-01"), ("明天", "2026-12-02"), ("后天", "2026-12-03"),
    ("2026-12-04", "2026-12-04"), ("12月1日", "2026-12-01"), ("12月5日", "2026-12-05"), ("1月2日", "2027-01-02"),
    ("2027年12月2日", "2027-12-02"), ("第二天", None), ("5日", None), ("2026-02-30", None),
])
def test_free_period_checks_only_resolvable_dates_without_trip_span(reference, day):
    text = f"{reference}下午空出来"
    expected = {day: {("end", "12:00")}} if day else {}
    assert quoted_free_periods(text, text, None, date(2026, 12, 1)) == expected


@pytest.mark.parametrize("quote", ["休息半小时", "三点休息", "三点休息半小时", "下午另外歇半小时"])
def test_rest_needs_both_edges_and_duration_in_its_own_quote(quote):
    rest = {"needed": True, "windows": [{"start": "15:00", "end": "18:00", "duration_min": 30}]}
    assert retain_quoted_rest(rest, quote, "下午三点休息半小时") == ({"needed": True, "windows": []}, True)


@pytest.mark.parametrize(("quote", "window"), [
    ("玩一天", {"start": "09:00", "end": "21:00"}), ("早点出发", {"start": "08:00"}),
    ("晚上回来", {"end": "22:00"}), ("九点出发", {"start": "10:00"}),
    ("三点出发", {"start": "15:30"}), ("随便逛逛", {"end": "24:00"}), ("十二点半", {"end": "24:00"}),
])
def test_unspoken_clock_or_minute_is_rejected(quote, window):
    with pytest.raises(InvalidChange, match="time_not_in_quote"):
        retain_quoted_day_windows(PREVIOUS, {"default": window}, quote, f"{quote}，其他人十点出发")


def test_removed_override_cannot_silently_change_its_effective_clocks():
    default = {"start": "09:00", "end": "18:00"}
    previous = {"default": default, "overrides": {"2026-11-21": {"start": "10:00", "end": "18:00"}}}
    proposed = {"default": default, "overrides": {}}
    with pytest.raises(InvalidChange, match="time_not_in_quote"):
        retain_quoted_day_windows(previous, proposed, "玩一天")
    assert retain_quoted_day_windows(previous, proposed, "第三天九点出发") == (proposed, [{"date": None, "edge": "end"}])
    assert retain_quoted_day_windows(previous, proposed, "晚上六点回来") == (previous, [{"date": None, "edge": "start"}])


@pytest.mark.parametrize("message,kept", [
    ("两个人，两个成人，其中一位是大学生", True),
    ("我们俩，两个成人，其中一个学生", True),
    ("两个人，其中一个学生", False),
])
def test_quoted_party_keeps_spoken_student_subset(message, kept):
    value = {"size": 2, "breakdown": {"adult": 2, "student": 1}}
    assert ("breakdown" in quoted_party(value, message)) is kept
