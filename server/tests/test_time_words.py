import json
from datetime import date
from pathlib import Path

import pytest

from bianliang.arrange.conversation import time_inputs
from bianliang.assistant.contract import ArrangeRequest
from bianliang.requirements.errors import InvalidChange
from bianliang.time_words import DATE_REF, DURATION_MINUTES, PERIOD_WINDOWS, SHOW_WINDOW_HINT, SHOW_WINDOWS, WORDS, resolve_date_words
from bianliang.workflow.time_quotes import quoted_free_periods, retain_quoted_day_windows, retain_quoted_rest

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
    ("明天下午，去河堤，留些拍照时间", {"period": "afternoon"}),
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
        "time_inputs": time_inputs(request, quote, text),
        "rest": retain_quoted_rest({"needed": True, "windows": REST_WINDOWS}, quote, text),
    }


@pytest.fixture(scope="module")
def time_words_baseline():
    return json.loads(Path(__file__).with_name("time_words_baseline.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text,fields", CASES, ids=[text for text, _ in CASES])
def test_existing_time_word_behavior(text, fields, time_words_baseline):
    assert json.loads(json.dumps(observe(text, fields))) == time_words_baseline[text]


@pytest.mark.parametrize(("token", "days"), [
    ("大后天", [6]), ("今早", [3]), ("今晚", [3]), ("今晨", [3]),
    ("明早", [4]), ("明晚", [4]), ("明晨", [4]),
    ("周四", [3]), ("周一", [7]), ("星期天", [6]), ("礼拜二", [8]),
    ("这周六", [5]), ("本周六", [5]), ("这星期六", [5]), ("这周一", []),
    ("下周一", [7]), ("下周四", [10]), ("下周日", [13]), ("下星期五", [11]), ("下礼拜六", [12]),
    ("周末", [5, 6]), ("这周末", [5, 6]), ("这个周末", [5, 6]),
    ("下周末", [12, 13]), ("下个周末", [12, 13]),
    ("第二天", [4]), ("5号", [5]), ("12月5日", [5]), ("2026-12-05", [5]),
])
def test_date_words_are_matched_whole_and_resolved_within_span(token, days):
    text = f"想在{token}去开封"
    span = {"start_date": "2026-12-03", "end_date": "2026-12-13"}
    assert [match[0] for match in DATE_REF.finditer(text)] == [token]
    assert resolve_date_words(text, span, date(2026, 12, 3)) == {f"2026-12-{day:02d}": token for day in days}


def test_date_words_exclude_past_weekend_days_and_days_outside_span():
    span = {"start_date": "2026-12-05", "end_date": "2026-12-10"}
    assert resolve_date_words("周末", span, date(2026, 12, 6)) == {"2026-12-06": "周末"}
    assert resolve_date_words("大后天，下周末", span, date(2026, 12, 10)) == {}
    assert resolve_date_words("下周一", {**span, "end_date": "2026-12-06"}, date(2026, 12, 3)) == {}


@pytest.mark.parametrize("text", ["上周一", "上个周末", "下下周一", "大大后天"])
def test_date_words_do_not_guess_from_suffixes_of_unknown_dates(text):
    span = {"start_date": "2026-12-03", "end_date": "2026-12-14"}
    assert resolve_date_words(text, span, date(2026, 12, 3)) == {}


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
    # 全天不是固定时长：「帮我安排」卡玩到 21:30（arrange/inputs.py 的 window_end）。
    (("一天", "全天"), None, "free_days", ("day", "day", None, None), None, None),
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
