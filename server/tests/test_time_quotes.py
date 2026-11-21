import pytest

from bianliang.requirements.errors import InvalidChange
from bianliang.workflow.time_quotes import clock_times_in_quote, retain_quoted_day_windows


@pytest.mark.parametrize(("quote", "clock"), [
    ("9点", "09:00"), ("九点", "09:00"), ("9:00", "09:00"), ("09:00", "09:00"),
    ("早上九点", "09:00"), ("上午9点", "09:00"), ("下午两点", "14:00"),
    ("晚上8点", "20:00"), ("20点", "20:00"), ("中午12点", "12:00"),
    ("八点半", "08:30"), ("9点半", "09:30"), ("十点一刻", "10:15"),
    ("晚上八点半", "20:30"), ("下午两点十五分", "14:15"),
    ("０９：３０", "09:30"), ("24:00", "24:00"),
    ("晚上12点", "24:00"),
])
def test_normalizes_explicit_clock(quote, clock):
    assert clock_times_in_quote(quote) == {"start": {clock}, "end": {clock}}


@pytest.mark.parametrize("quote", [
    "玩一天", "早点出发", "晚上回来", "提前两小时出发", "多待半小时", "下周六两人",
    "19:60", "9:000", "19:00:00", "29点", "24点半", "109点", "九十九点",
])
def test_no_explicit_valid_clock(quote):
    assert clock_times_in_quote(quote) == {"start": set(), "end": set()}


@pytest.mark.parametrize(("quote", "start", "end"), [
    ("早上九点到晚上八点", {"09:00"}, {"20:00"}),
    ("09:00–20:00", {"09:00"}, {"20:00"}),
    ("第三天十点出发", {"10:00"}, set()),
    ("出发时间：10:00", {"10:00"}, set()),
    ("八点半出发，晚上十点一刻回来", {"08:30"}, {"22:15"}),
])
def test_assigns_explicit_window_edges(quote, start, end):
    assert clock_times_in_quote(quote) == {"start": start, "end": end}


@pytest.mark.parametrize(("quote", "message"), [("8点", "晚上8点回来"), ("9点", "9点半出发"), ("9点", "19点回来")])
def test_clock_cut_out_of_a_longer_expression_is_not_evidence(quote, message):
    assert clock_times_in_quote(quote, message) == {"start": set(), "end": set()}


def test_preserves_departure_role_for_a_clock_quoted_without_the_action():
    assert clock_times_in_quote("十点", "第三天十点出发") == {"start": {"10:00"}, "end": set()}


def test_removed_override_cannot_silently_change_its_effective_clocks():
    default = {"start": "09:00", "end": "18:00"}
    previous = {"default": default, "overrides": {"2026-11-21": {"start": "10:00", "end": "18:00"}}}
    proposed = {"default": default, "overrides": {}}
    with pytest.raises(InvalidChange, match="time_not_in_quote"):
        retain_quoted_day_windows(previous, proposed, "玩一天")
    assert retain_quoted_day_windows(previous, proposed, "第三天九点出发") == (proposed, [{"date": None, "edge": "end"}])
    assert retain_quoted_day_windows(previous, proposed, "晚上六点回来") == (previous, [{"date": None, "edge": "start"}])
