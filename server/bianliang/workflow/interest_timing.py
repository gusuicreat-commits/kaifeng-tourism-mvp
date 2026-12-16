import re
from datetime import date, timedelta
from unicodedata import normalize

from bianliang.assistant.contract import InterestTiming
from bianliang.time_words import ARRANGE_PERIOD_EVIDENCE, DATE_REF, PERIOD_WINDOWS, WORDS, number, resolve_date_words, upcoming_date_span
from bianliang.workspace.schemas import NoteTiming, TimingExpression


def resolve_interest_date(date_quote, span, today) -> TimingExpression:
    text = normalize("NFKC", date_quote)
    dates = resolve_date_words(text, span, today)
    if not dates:
        references = list(DATE_REF.finditer(text))
        if len(references) == 1:
            reference = references[0]
            if reference["ordinal"] and 1 <= (ordinal := number(reference["ordinal"])) <= 3:
                return {"trip_day": ordinal, "date_label": reference[0]}
            if reference["relative"] in ("今天", "明天", "后天") or reference["iso"] or reference["day_part"]:
                dates = resolve_date_words(reference[0], {"start_date": str(date.min), "end_date": str(date.max)}, today)
            elif not span and (reference["weekday"] or reference["relative"]):
                dates = resolve_date_words(reference[0], upcoming_date_span(today), today, upcoming=True)
    if len(dates) == 1:
        day, label = next(iter(dates.items()))
        match = DATE_REF.fullmatch(label)
        if match and match["day_part"]:
            label = label[0] + "天"
        return {"date": day, "date_label": label}
    return {}


def period_in_quote(period, quote):
    """总纲第 5、6 节：时段词或时段表里同组的说法（如“今晚”“明早”“午后”）在摘录里即可。"""
    evidence = ARRANGE_PERIOD_EVIDENCE.get(WORDS[period].arrange_period, {}) if period in WORDS else {}
    return period in quote or any(word in quote for word in evidence)


def ground_interest_timing(timing: InterestTiming, text: str, previous: tuple[str, date] | None,
                           span: dict | None, today: date) -> tuple[TimingExpression, bool, list[str]]:
    from bianliang.workflow.time_quotes import clock_grounded, spoken_clocks

    from_previous = timing.quote not in text
    if from_previous:
        if previous is None or timing.quote not in previous[0]:
            return {}, False, ["timing_not_in_quote"]
        text, today = previous
    resolved: TimingExpression = {}
    rejected = []
    if timing.date_quote:
        if timing.date_quote not in timing.quote:
            rejected.append("date_not_in_quote")
        elif not (resolved := resolve_interest_date(timing.date_quote, span, today)):
            rejected.append("date_unresolved")
    if timing.clock and clock_grounded(timing.clock, spoken_clocks(timing.quote, text)):
        resolved.update(start=timing.clock, time_label=timing.clock)
        return resolved, from_previous, rejected
    if timing.period:
        if period_in_quote(timing.period, timing.quote):
            start, end = PERIOD_WINDOWS[timing.period]
            resolved.update(start=start, end=end, time_label=timing.period)
        else:
            rejected.append("period_not_in_quote")
    if timing.clock:
        rejected.append("clock_not_in_quote")
    return resolved, from_previous, rejected



# 素材篮备注里说到的时段：说法 → 时段词（PERIOD_WINDOWS 的键）。单字“早”“晚”“夜”含义太宽，不认。
NOTE_PERIODS = {
    "早上": "早上", "上午": "上午", "早晨": "早上", "清早": "早上", "一早": "早上", "早饭": "早上", "早餐": "早上",
    "中午": "中午", "午饭": "中午", "午餐": "中午",
    "下午": "下午", "午后": "下午",
    "傍晚": "傍晚",
    "晚上": "晚上", "晚饭": "晚上", "晚餐": "晚上",
    "夜里": "夜里", "夜宵": "夜宵", "宵夜": "夜宵",
}
_NOTE_CLAUSES = re.compile(r"[，。；！？、,.;!?\n]")
_NOTE_NEGATIONS = re.compile(r"不|别|没|避免|避开|除了|以外|之外")
_NOT_NEGATIONS = re.compile(r"特别|不错|不过")


def _note_date(reference, span) -> TimingExpression:
    """备注里的日期只认行程里的第几天、行程范围内的星期和日期，或写明年份的日期；相对今天的说法一律不认。"""
    label = reference[0]
    if reference["relative"] or reference["day_part"] or reference["weekend"] or reference["week_prefix"]:
        return {}
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date")) if span else (None, None)
    if reference["ordinal"]:
        index = number(reference["ordinal"])
        if not start:
            return {"trip_day": index, "date_label": label} if 1 <= index <= 3 else {}
        day = start + timedelta(days=index - 1)
        return {"date": str(day), "date_label": label} if index >= 1 and day <= end else {}
    if reference["iso"] or reference["year"]:
        days = list(resolve_date_words(label, {"start_date": str(date.min), "end_date": str(date.max)}, date.min))
        if len(days) != 1 or (start and not str(start) <= days[0] <= str(end)):
            return {}
        return {"date": days[0], "date_label": label}
    if not start:
        return {}
    if reference["weekday"]:
        weekday = "一二三四五六日天".index(reference["weekday"]) % 7 if reference["weekday"] != "天" else 6
        days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        days = [str(day) for day in days if day.weekday() == weekday]
    else:
        days = list(resolve_date_words(label, span, start))
    return {"date": days[0], "date_label": label} if len(days) == 1 else {}


def note_timing(note: str | None, span: dict | None) -> NoteTiming | None:
    """素材篮备注里写的时段、日期，整理成待游客点一下确认的时段偏好；说不准的一律不给。

    quote 只取认出的时间原话（如“第二天晚上”），备注里的其他内容不随偏好进入快照和小汴梁。
    """
    text = "".join(normalize("NFKC", note or "").split())
    periods, dates, fragments = [], [], []
    for clause in filter(None, _NOTE_CLAUSES.split(text)):
        found = [(clause.index(word), word) for word in NOTE_PERIODS if word in clause]
        references = list(DATE_REF.finditer(clause))
        if (found or references) and _NOTE_NEGATIONS.search(_NOT_NEGATIONS.sub("", clause)):
            return None
        periods += [NOTE_PERIODS[word] for _, word in found]
        dates += references
        fragments += sorted([(reference.start(), reference[0]) for reference in references] + found)
    windows = {PERIOD_WINDOWS[period] for period in periods}
    if len(windows) > 1 or len({reference[0] for reference in dates}) > 1 or not (periods or dates):
        return None
    timing: TimingExpression = {}
    if dates and not (timing := _note_date(dates[0], span)):
        return None
    if periods:
        label = min(periods, key=list(NOTE_PERIODS.values()).index)
        start, end = PERIOD_WINDOWS[label]
        timing.update(start=start, end=end, time_label=label)
    quote = "".join(dict.fromkeys(fragment for _, fragment in fragments))
    return {"timing": timing, "quote": quote}
