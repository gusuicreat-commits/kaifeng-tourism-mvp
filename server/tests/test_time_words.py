import json
from datetime import date
from pathlib import Path

import pytest

from bianliang.arrange.conversation import time_inputs
from bianliang.assistant.contract import ArrangeRequest
from bianliang.requirements.errors import InvalidChange
from bianliang.time_words import DURATION_MINUTES, PERIOD_WINDOWS, SHOW_WINDOW_HINT, SHOW_WINDOWS, WORDS, clock_value
from bianliang.workflow.interest_timing import interest_timing
from bianliang.workflow.time_quotes import (
    quoted_free_periods, rest_clocks, retain_quoted_day_windows, retain_quoted_rest,
)

TODAY = date(2026, 12, 1)
SPAN = {"start_date": "2026-12-01", "end_date": "2026-12-03"}
PREVIOUS = {"default": {"start": "09:00", "end": "21:30"}, "overrides": {}}
REST_WINDOWS = [
    {"start": start, "end": end, "duration_min": 30}
    for start, end in (("08:00", "12:00"), ("11:00", "14:00"), ("12:00", "18:00"), ("17:00", "19:30"),
                       ("18:00", "22:00"), ("20:00", "24:00"), ("13:00", "14:30"), ("01:00", "02:30"))
]
CASES = [
    ("早上到书店歇半小时", {"period": "morning"}),
    ("上午到书店歇半小时", {"period": "morning"}),
    ("中午在桥边歇半小时", {}),
    ("下午在湖边歇半小时", {"period": "afternoon"}),
    ("傍晚在巷口歇半小时", {"period": "evening"}),
    ("晚上在客栈歇半小时", {"period": "evening"}),
    ("夜里去茶馆歇半小时", {"period": "evening"}),
    ("夜宵后在店里歇半小时", {"period": "evening"}),
    ("早上一点出发去渡口", {"period": "morning", "start": "01:00"}),
    ("上午2点半开始游园", {"period": "morning", "start": "02:30"}),
    ("上午十二点从旅店开始", {"period": "morning", "start": "12:00"}),
    ("早上12:30出发去书院", {"period": "morning", "start": "12:30"}),
    ("中午一点出发去河堤", {"start": "13:00"}),
    ("中午1点到两点半在亭子休息半小时", {"start": "01:00", "end": "02:30"}),
    ("中午两点半出发去画廊", {"start": "02:30"}),
    ("中午3:00回来拿行李", {"end": "03:00"}),
    ("中午十二点结束游览", {"end": "12:00"}),
    ("中午在旅店一点出发", {"start": "01:00"}),
    ("中午先见朋友，午饭后两点出发", {"start": "02:00"}),
    ("中午三点一刻从南门出发", {"start": "03:15"}),
    ("下午一点出发去看展", {"period": "afternoon", "start": "13:00"}),
    ("下午2:30在院里开始", {"period": "afternoon", "start": "14:30"}),
    ("下午十二点半回来歇脚", {"period": "afternoon", "end": "12:30"}),
    ("下午在鼓楼两点三刻出发", {"period": "afternoon", "start": "14:45"}),
    ("傍晚五点半出发去看灯", {"period": "evening", "start": "17:30"}),
    ("傍晚6:00开始看展", {"period": "evening", "start": "06:00"}),
    ("傍晚十二点从车站出发", {"period": "evening", "start": "12:00"}),
    ("晚上1点回来取伞", {"period": "evening", "end": "13:00"}),
    ("晚上两点半回来取票", {"period": "evening", "end": "14:30"}),
    ("晚上十二点结束表演", {"period": "evening", "end": "24:00"}),
    ("晚上12点半结束散步", {"period": "evening", "end": "24:00"}),
    ("晚上在旅店十二点回来", {"period": "evening", "end": "12:00"}),
    ("晚上24:00返回酒店", {"period": "evening", "end": "24:00"}),
    ("夜里一点回来取外套", {"period": "evening", "end": "01:00"}),
    ("夜里两点半开始看灯", {"period": "evening", "start": "14:30"}),
    ("夜里12:00返回车站", {"period": "evening", "end": "12:00"}),
    ("夜宵一点半出发去排队", {"period": "evening", "start": "01:30"}),
    ("夜宵两点在街口结束", {"period": "evening", "end": "02:00"}),
    ("夜宵十二点回来等车", {"period": "evening", "end": "12:00"}),
    ("七点半去夜市看看", {"start": "19:30"}),
    ("上午九点去夜市拍照", {"period": "morning", "start": "09:00"}),
    ("上午逛夜市，十二点才回来", {"period": "morning", "end": "12:00"}),
    ("下午四点出发，六点前回来", {"period": "afternoon", "start": "16:00", "end": "18:00"}),
    ("下午四点出发、6:00前返回", {"period": "afternoon", "start": "16:00", "end": "06:00"}),
    ("傍晚四点出发六点以前结束", {"period": "evening", "start": "04:00", "end": "06:00"}),
    ("下午四点出发，先用餐再六点前回来", {"period": "afternoon", "start": "16:00", "end": "18:00"}),
    ("明天上午留给我自己逛", {"period": "morning", "start": "12:00", "date": "2026-12-02"}),
    ("明天早上空出来吧", {"period": "morning", "start": "12:00", "date": "2026-12-02"}),
    ("第三天下午我自己逛啦", {"period": "afternoon", "end": "12:00", "date": "2026-12-03"}),
    ("后天晚上不用再安排", {"period": "evening", "end": "18:00", "date": "2026-12-03"}),
    ("明天晚上不用安排戏曲", {"period": "evening", "end": "18:00", "date": "2026-12-02"}),
    ("明天上午别自己逛", {"period": "morning", "start": "12:00", "date": "2026-12-02"}),
    ("明天中午空出来", {"start": "14:00", "date": "2026-12-02"}),
    ("明天傍晚自己逛", {"period": "evening", "end": "17:00", "date": "2026-12-02"}),
    ("第二天夜里空出来", {"period": "evening", "end": "20:00", "date": "2026-12-02"}),
    ("第二天夜宵时自己逛", {"period": "evening", "end": "20:00", "date": "2026-12-02"}),
    ("明天全天都空出来", {"period": "day", "date": "2026-12-02"}),
    ("明天一天自己逛", {"period": "day", "date": "2026-12-02"}),
    ("帮我排整天的游览", {"period": "day"}),
    ("给我们安排一整天", {"period": "day"}),
    ("第二天帮我排半天", {"duration": "half_day"}),
    ("傍晚只逛半天，帮我排", {"period": "evening", "duration": "half_day"}),
    ("下午只玩两个钟头", {"period": "afternoon", "duration": "2h"}),
    ("现在去，晚上只要两小时", {"period": "evening", "duration": "2h", "now": True}),
    ("马上出发，下午四点前回来", {"period": "afternoon", "end": "16:00", "now": True}),
    ("明天下午，去河堤，留些拍照时间", {"period": "afternoon", "interest_quote": "河堤"}),
    ("中午在古塔，改到下午两点半出发", {"period": "afternoon", "start": "14:30", "quote": "下午两点半出发"}),
    ("开始时间改到下午３：３０，七点半返回", {"period": "afternoon", "start": "15:30", "end": "07:30"}),
    ("夜里一点至两点歇半小时", {"period": "evening", "start": "01:00", "end": "02:00"}),
    ("12月3日晚上23:00到24:00散步", {"period": "evening", "start": "23:00", "end": "24:00"}),
]


def observe(text, fields):
    quote = fields.get("quote", text)
    request = ArrangeRequest(**fields)
    boundaries = quoted_free_periods(quote, text, SPAN, TODAY)
    proposed = {edge: fields[edge] for edge in ("start", "end") if edge in fields}
    proposed = proposed or {"start": "08:00", "end": "22:00"}
    proposed = {"overrides": {fields["date"]: proposed}} if "date" in fields else {"default": proposed}
    try:
        day_windows = retain_quoted_day_windows(PREVIOUS, proposed, quote, text, free_periods=boundaries)
    except InvalidChange as error:
        day_windows = error.reason
    return {
        "day_windows": day_windows,
        "rest_clocks": sorted(rest_clocks(text)),
        "free_periods": boundaries,
        "interest_timing": interest_timing(text, fields.get("interest_quote", quote), SPAN, TODAY),
        "time_inputs": time_inputs(request, quote, text),
        "rest": retain_quoted_rest({"needed": True, "windows": REST_WINDOWS}, text),
    }


@pytest.fixture(scope="module")
def time_words_baseline():
    return json.loads(Path(__file__).with_name("time_words_baseline.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text,fields", CASES, ids=[text for text, _ in CASES])
def test_existing_time_word_behavior(text, fields, time_words_baseline):
    assert json.loads(json.dumps(observe(text, fields))) == time_words_baseline[text]


@pytest.mark.parametrize("words,window,free,arrange,show,minutes", [
    (("早上", "上午"), ("08:00", "12:00"), ("start", "12:00"),
     ("morning", "half_day", "09:00", None), ("00:00", "12:00"), None),
    (("中午",), ("11:00", "14:00"), None, None, None, None),
    (("下午",), ("12:00", "18:00"), ("end", "12:00"),
     ("afternoon", "half_day", "13:00", None), ("12:00", "18:00"), None),
    (("傍晚",), ("17:00", "19:30"), None, None, None, None),
    (("晚上",), ("18:00", "22:00"), ("end", "18:00"),
     ("evening", "custom", "18:00", "21:30"), ("18:00", "24:00"), None),
    (("夜里", "夜宵"), ("20:00", "24:00"), None, None, ("18:00", "24:00"), None),
    (("半天",), None, None, None, None, ("half_day", 240)),
    (("一天", "全天"), None, "free_days", ("day", "day", None, None), None, ("day", 720)),
])
def test_dialog_rules_section_six(words, window, free, arrange, show, minutes):
    for word in words:
        row = WORDS[word]
        assert row.words == words
        assert row.window == PERIOD_WINDOWS.get(word) == window
        assert row.free == free
        defaults = row.arrange_defaults
        assert (None if defaults is None else (row.arrange_period, defaults.duration, defaults.start, defaults.end)) == arrange
        assert SHOW_WINDOWS.get(row.show_period) == show
        assert row.duration == minutes
        if minutes:
            assert DURATION_MINUTES[minutes[0]] == minutes[1]


def test_show_tool_keeps_its_period_description():
    assert SHOW_WINDOW_HINT == "上午为 00:00–12:00，下午为 12:00–18:00，晚上为 18:00–24:00"


@pytest.mark.parametrize("period,expected_hours", [
    (None, (1, 2, 12)), ("早上", (1, 2, None)), ("上午", (1, 2, None)),
    ("中午", (13, 14, 12)), ("下午", (13, 14, 12)), ("傍晚", (13, 14, 12)),
    ("晚上", (13, 14, 24)), ("夜里", (13, 14, 12)), ("夜宵", (13, 14, 12)),
    ("半天", (1, 2, 12)), ("一天", (1, 2, 12)), ("全天", (1, 2, 12)),
    ("整天", (1, 2, 12)), ("一整天", (1, 2, 12)), ("两小时", (1, 2, 12)), ("夜市", (1, 2, 12)),
])
def test_clock_value_by_period(period, expected_hours):
    assert clock_value(None, period=period) is None
    for hours in (("一", "两", "十二"), ("1", "2", "12")):
        for hour, expected in zip(hours, expected_hours):
            assert clock_value(hour, period=period) == (None if expected is None else f"{expected:02d}:00")
            for minute in ("半", "30", "三十分"):
                half_past = None if expected in (None, 24) else f"{expected:02d}:30"
                assert clock_value(hour, minute, period=period) == half_past


@pytest.mark.parametrize("hour,minute,period,context,text,expected", [
    ("三", None, "下午", "standard", "", "15:00"),
    ("一", None, "中午", "daily", "", "01:00"),
    ("两", "半", "中午", "daily", "", "02:30"),
    ("两", "半", "中午", "interest_hint", "", "14:30"),
    ("三", "一刻", "中午", "standard", "", "03:15"),
    ("十二", None, "晚上", "interest_hint", "", "12:00"),
    ("十二", "00", "上午", "interest_hint", "", "12:00"),
    ("七", "半", None, "interest_hint", "七点半去夜市", "19:30"),
    ("七", "半", None, "daily", "七点半去夜市", "07:30"),
    ("25", "00", None, "standard", "", None),
    ("24", "01", None, "standard", "", None),
    ("23", "60", None, "standard", "", None),
])
def test_clock_value_legacy_contexts(hour, minute, period, context, text, expected):
    assert clock_value(hour, minute, period=period, context=context, text=text) == expected
