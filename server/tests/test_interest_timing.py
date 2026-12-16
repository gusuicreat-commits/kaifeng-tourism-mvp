from datetime import date

import pytest

from bianliang.assistant.contract import InterestTiming, parse_result
from bianliang.assistant.dialog_regression import problems
from bianliang.workflow.interest_timing import ground_interest_timing, note_timing, resolve_interest_date


TODAY = date(2026, 11, 18)
SPAN = {"start_date": "2026-11-19", "end_date": "2026-11-20"}


@pytest.mark.parametrize(("quote", "span", "expected"), [
    ("第二天", SPAN, {"date": "2026-11-20", "date_label": "第二天"}),
    ("第二天", None, {"trip_day": 2, "date_label": "第二天"}),
    ("第四天", SPAN, {}),
    ("今天", None, {"date": "2026-11-18", "date_label": "今天"}),
    ("明天", SPAN, {"date": "2026-11-19", "date_label": "明天"}),
    ("后天", None, {"date": "2026-11-20", "date_label": "后天"}),
    ("11月20日", SPAN, {"date": "2026-11-20", "date_label": "11月20日"}),
    ("20号", SPAN, {"date": "2026-11-20", "date_label": "20号"}),
    ("31号", SPAN, {}),
    ("2026-11-20", None, {"date": "2026-11-20", "date_label": "2026-11-20"}),
    ("2026-11-31", SPAN, {}),
    ("19号或20号", SPAN, {}),
])
def test_resolve_only_quoted_date(quote, span, expected):
    assert resolve_interest_date(quote, span, TODAY) == expected


def test_sunday_weekend_interest_needs_a_trip_span():
    today = date(2026, 12, 13)
    span = {"start_date": str(today), "end_date": str(today)}
    assert resolve_interest_date("周末", None, today) == {}
    assert resolve_interest_date("周末", span, today) == {"date": str(today), "date_label": "周末"}
    assert resolve_interest_date("周日", None, today) == {"date": str(today), "date_label": "周日"}


@pytest.mark.parametrize("in_span", [True, False])
def test_next_monday_interest_keeps_period_even_when_date_is_outside_trip(in_span):
    quote = "下周一下午"
    span = {"start_date": "2026-12-06", "end_date": "2026-12-07" if in_span else "2026-12-06"}
    timing = InterestTiming(quote=quote, date_quote="下周一", period="下午")
    expected = {"start": "12:00", "end": "18:00", "time_label": "下午"}
    if in_span:
        expected.update(date="2026-12-07", date_label="下周一")
    assert ground_interest_timing(timing, f"{quote}去龙亭", None, span, date(2026, 12, 3)) == (
        expected, False, [] if in_span else ["date_unresolved"])


@pytest.mark.parametrize(("text", "previous", "expected", "from_previous", "rejected"), [
    ("明天下午去龙亭", None, "2026-11-19", False, []),
    ("明天下午去龙亭", ("明天下午有空", date(2026, 11, 19)), "2026-11-19", False, []),
    ("下午去龙亭", ("明天下午有空", date(2026, 11, 19)), "2026-11-20", True, []),
    ("明天 下午去龙亭", ("上午有空", TODAY), None, False, ["timing_not_in_quote"]),
    ("就龙亭吧", None, None, False, ["timing_not_in_quote"]),
])
def test_interest_timing_quote_must_be_verbatim_from_one_message(text, previous, expected, from_previous, rejected):
    timing = InterestTiming(quote="明天下午", date_quote="明天", period="下午")
    resolved = {"date": expected, "date_label": "明天", "start": "12:00", "end": "18:00", "time_label": "下午"} if expected else {}
    assert ground_interest_timing(timing, text, previous, SPAN, TODAY) == (resolved, from_previous, rejected)


@pytest.mark.parametrize(("quote", "period", "clock", "expected", "rejected"), [
    ("中午一点", "中午", "13:00", {"start": "13:00", "time_label": "13:00"}, []),
    # The dialogue rules check numbers modulo 12. The model chooses AM or PM.
    ("七点", None, "07:00", {"start": "07:00", "time_label": "07:00"}, []),
    ("七点去夜市", None, "19:00", {"start": "19:00", "time_label": "19:00"}, []),
    ("上午十点半", "上午", "10:30", {"start": "10:30", "time_label": "10:30"}, []),
    ("19:10", None, "19:10", {"start": "19:10", "time_label": "19:10"}, []),
    ("上午十点半", "上午", "10:00", {"start": "08:00", "end": "12:00", "time_label": "上午"}, ["clock_not_in_quote"]),
    ("傍晚五点", "下午", "17:00", {"start": "17:00", "time_label": "17:00"}, []),
])
def test_clock_grounding_keeps_model_clock_or_grounded_period(quote, period, clock, expected, rejected):
    timing = InterestTiming(quote=quote, period=period, clock=clock)
    assert ground_interest_timing(timing, f"{quote}逛龙亭", None, SPAN, TODAY) == (expected, False, rejected)


def test_clock_in_the_message_does_not_ground_a_different_excerpt():
    timing = InterestTiming(quote="上午逛龙亭", period="上午", clock="10:00")
    assert ground_interest_timing(timing, "上午逛龙亭，十点去书店", None, SPAN, TODAY) == (
        {"start": "08:00", "end": "12:00", "time_label": "上午"}, False, ["clock_not_in_quote"])


@pytest.mark.parametrize(("date_quote", "reason"), [("明天", "date_not_in_quote"), ("31号", "date_unresolved")])
def test_unusable_date_does_not_discard_period(date_quote, reason):
    timing = InterestTiming(quote="31号夜里", date_quote=date_quote, period="夜里")
    assert ground_interest_timing(timing, "31号夜里去龙亭，明天去看戏", None, SPAN, TODAY) == (
        {"start": "20:00", "end": "24:00", "time_label": "夜里"}, False, [reason])


@pytest.mark.parametrize(("action", "raw", "kept", "reasons"), [
    ("add", {"quote": "晚上", "period": "晚上", "unused": None}, {"quote": "晚上", "period": "晚上"}, []),
    ("add", {"quote": "明天", "date_quote": "明天", "period": "午夜", "clock": "24:00"},
     {"quote": "明天", "date_quote": "明天"}, ["invalid_period", "invalid_clock"]),
    ("add", {"quote": "明天", "clock": "七点"}, None, ["invalid_clock"]),
    ("add", {"quote": "明天"}, None, ["malformed_timing"]),
    ("add", {"quote": "", "period": "晚上"}, None, ["malformed_timing"]),
    ("add", {"period": "晚上"}, None, ["malformed_timing"]),
    ("add", "晚上", None, ["malformed_timing"]),
    ("remove", {"quote": "晚上", "period": "晚上"}, None, ["timing_not_allowed"]),
])
def test_parse_result_discards_bad_timing_without_losing_interest(action, raw, kept, reasons):
    model, rejected, _ = parse_result({"interest_changes": [
        {"action": action, "item_id": "place:park", "quote": "龙亭", "timing": raw}]})
    change, = model.interest_changes
    assert change.action == action
    assert (change.timing.model_dump(exclude_none=True) if change.timing else None) == kept
    assert rejected == [{"kind": "interest_timing", "item_id": "place:park", "reason": reason} for reason in reasons]


def test_regression_scores_timing_on_a_single_applied_interest():
    expect = {"interest": "add", "timing": {"date_label": "明天", "time_label": "15:00"}}
    effect = {"kind": "interest", "action": "add"}
    row = {"stop_reason": "final", "applied": [{**effect, "timing": {"date_label": "明天"}},
                                             {**effect, "timing": {"time_label": "15:00"}}]}
    assert problems(row, expect)
    row["applied"].append({**effect, "timing": {**expect["timing"], "start": "15:00"}})
    assert problems(row, expect) == []


@pytest.mark.parametrize("quote, period, grounded", [
    ("今晚去夜市", "晚上", True), ("明早去龙亭", "上午", True), ("午后去鼓楼", "下午", True),
    ("中午去吃饭", "中午", True), ("去龙亭", "晚上", False), ("早上去包公祠", "下午", False),
])
def test_period_grounded_by_time_word_table_synonyms(quote, period, grounded):
    # 总纲第 5、6 节：时段词或时段表里同组说法在摘录里才采用（与「帮我安排」卡的 ARRANGE_PERIOD_EVIDENCE 同一张表）。
    timing, _, rejected = ground_interest_timing(InterestTiming(quote=quote, period=period), quote, None, None, date(2026, 12, 2))
    assert (timing.get("time_label") == period) is grounded and (rejected == []) is grounded


@pytest.mark.parametrize("quote, date_quote, period, expected", [
    ("今晚想去鼓楼夜市", "今晚", "晚上", {"date": "2026-12-02", "date_label": "今天", "start": "18:00", "end": "22:00", "time_label": "晚上"}),
    ("明早去龙亭", "明早", "上午", {"date": "2026-12-03", "date_label": "明天", "start": "08:00", "end": "12:00", "time_label": "上午"}),
    ("明晚去夜市", "明晚", "晚上", {"date": "2026-12-03", "date_label": "明天", "start": "18:00", "end": "22:00", "time_label": "晚上"}),
])
def test_day_part_words_resolve_date_and_period(quote, date_quote, period, expected):
    span = {"start_date": "2026-12-02", "end_date": "2026-12-04"}
    timing, _, rejected = ground_interest_timing(InterestTiming(quote=quote, date_quote=date_quote, period=period),
                                                 quote, None, span, date(2026, 12, 2))
    assert timing == expected and rejected == []



MORNING = {"start": "08:00", "end": "12:00", "time_label": "早上"}
EVENING = {"start": "18:00", "end": "22:00", "time_label": "晚上"}
LATER = {"start_date": "2027-01-15", "end_date": "2027-01-16"}


@pytest.mark.parametrize(("note", "span", "timing", "quote"), [
    ("我想早上吃这个", None, MORNING, "早上"),
    ("早饭吃这个，不要辣", None, MORNING, "早饭"),
    ("特别想早上去", None, MORNING, "早上"),
    ("特别想吃早餐", None, MORNING, "早餐"),
    ("特别想去看晚上的灯", None, EVENING, "晚上"),
    ("早上吃，味道不错", None, MORNING, "早上"),
    ("上午去", None, {"start": "08:00", "end": "12:00", "time_label": "上午"}, "上午"),
    ("想吃夜宵", None, {"start": "20:00", "end": "24:00", "time_label": "夜宵"}, "夜宵"),
    ("第二天晚上去", SPAN, {"trip_day": 2, "date_label": "第二天", **EVENING}, "第二天晚上"),
    ("周五早上去", LATER, {"date": "2027-01-15", "date_label": "周五", **MORNING}, "周五早上"),
    ("周六一早去", LATER, {"date": "2027-01-16", "date_label": "周六", **MORNING}, "周六一早"),
    ("早上去人少，不想排队", None, MORNING, "早上"),
    ("晚上周边逛逛", None, EVENING, "晚上"),
    ("中午饭后去", None, {"start": "11:00", "end": "14:00", "time_label": "中午"}, "中午"),
    ("第二天晚上去", None, {"trip_day": 2, "date_label": "第二天", **EVENING}, "第二天晚上"),
    ("20号", SPAN, {"date": "2026-11-20", "date_label": "20号"}, "20号"),
    ("2026年11月20日晚上去", None, {"date": "2026-11-20", "date_label": "2026年11月20日", **EVENING}, "2026年11月20日晚上"),
    ("周五上午去", LATER, {"date": "2027-01-15", "date_label": "周五", "start": "08:00", "end": "12:00", "time_label": "上午"}, "周五上午"),
    ("排队的人多，晚上去，记得带身份证", None, EVENING, "晚上"),
    ("1月15号晚上", LATER, {"date": "2027-01-15", "date_label": "1月15号", **EVENING}, "1月15号晚上"),
    ("在三楼，周五晚上去", LATER, {"date": "2027-01-15", "date_label": "周五", **EVENING}, "周五晚上"),
    ("景区周五晚上去", LATER, {"date": "2027-01-15", "date_label": "周五", **EVENING}, "周五晚上"),
    ("景区第二天晚上去", SPAN, {"trip_day": 2, "date_label": "第二天", **EVENING}, "第二天晚上"),
    ("周一一早去", LATER | {"start_date": "2027-01-18", "end_date": "2027-01-18"},
     {"date": "2027-01-18", "date_label": "周一", **MORNING}, "周一一早"),
    ("第二天晚上", {"start_date": "9999-12-31", "end_date": "9999-12-31"}, None, None),
])
def test_note_timing_quotes_only_the_time_words(note, span, timing, quote):
    assert note_timing(note, span) == ({"timing": timing, "quote": quote} if timing else None)


@pytest.mark.parametrize(("note", "span"), [
    # 说不准的不给：没写时间、两个时段、否定、相对日期、行程外的日期、没定行程日期时的“几号”“星期几”。
    ("要排队也想吃", SPAN), ("上午或下午都行", None), ("不要早上去", None), ("上午没空", None),
    ("尽量避免晚上去", None), ("别第二天去", SPAN), ("明早吃", SPAN), ("明天下午", SPAN), ("下周五上午", LATER),
    ("周末去", LATER), ("第二天或第三天", SPAN), ("第三天晚上", SPAN), ("第四天下午", None), ("20号下午", None),
    ("周五上午", None), ("2026年11月25日晚上", SPAN), ("晚上不过去", None), ("晚上，千万别去，人多", None), ("别排在晚上", None),
    ("下个周五晚上去", LATER), ("上周五晚上去过了", LATER),
    ("15、16号下午都行", LATER), ("15或者16号下午都可以", LATER), ("周五或者六晚上去", LATER),
    ("晚上去，第二天返程", SPAN), ("请勿晚上去", None), ("晚上，尽量避开", None), ("晚上，别再去了", None),
    ("去年1月15日晚上去过", LATER), ("周五、六晚上都行", LATER), ("明日上午去", None), ("次日上午", SPAN), ("", None), (None, None),
    # 写了几点、隔句的“不想再去”、共用“天”的并列、门牌号的“号”。
    ("早上7点前吃完", None), ("晚上8:30以后", None), ("周五晚上去，还是不想再去了", LATER), ("第一或第二天晚上去", SPAN),
    ("地址在中山路115号，晚上去", LATER), ("中山路15号晚上去", LATER),
    ("早上7点30前吃完", None), ("周五8:30前到", LATER), ("从15号门进，晚上去", LATER), ("在15号楼门口集合", LATER),
    ("晚上去\n第二天返程", SPAN), ("晚上去" + "。" * 300, None),
    ("晚上，去不了", None), ("晚上，别给我安排", None), ("周六日晚上都行", LATER), ("周五六晚上都行", LATER),
    ("周五晚上八时三十前到", LATER), ("周五18时30前到", LATER),
])
def test_note_timing_skips_unclear_notes(note, span):
    assert note_timing(note, span) is None
