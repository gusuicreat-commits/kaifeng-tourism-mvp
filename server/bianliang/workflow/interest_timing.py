import re
from datetime import date, timedelta
from unicodedata import normalize

from bianliang.assistant.contract import InterestTiming
from bianliang.time_words import ARRANGE_PERIOD_EVIDENCE, NUMBER, PERIOD_WINDOWS, WORDS, number
from bianliang.workspace.schemas import TimingExpression


DATE_REF = re.compile(
    rf"(?P<relative>今天|明天|后天)|第\s*(?P<ordinal>{NUMBER})\s*[天日]"
    rf"|(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})|(?:(?P<month>{NUMBER})月)?(?P<day>{NUMBER})[日号]"
)


def date_references(text, span, today):
    if not span:
        return {}
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date"))
    result = {}
    for match in DATE_REF.finditer(normalize("NFKC", text)):
        if match["relative"]:
            candidates = [today + timedelta(days=("今天", "明天", "后天").index(match["relative"]))]
        elif match["ordinal"]:
            index = number(match["ordinal"])
            candidates = [start + timedelta(days=index - 1)] if index else []
        elif match["iso"]:
            try:
                candidates = [date.fromisoformat(match["iso"])]
            except ValueError:
                candidates = []
        else:
            candidates = [day for index in range((end - start).days + 1)
                          if (day := start + timedelta(days=index)).day == number(match["day"])
                          and (not match["month"] or day.month == number(match["month"]))]
        for candidate in candidates:
            if start <= candidate <= end:
                result[str(candidate)] = match[0]
    return result


# “今晚”“明早”这类日期 + 时段合写的说法，日期部分按这张表换算（时段部分由 period 核对）。
# 只用于景点时段偏好；「帮我安排」卡与留空另有处理，不共用，避免把“晚”当日期删掉。
DAY_PART_DATES = {"今早": "今天", "今晨": "今天", "今晚": "今天", "明早": "明天", "明晨": "明天", "明晚": "明天"}


def resolve_interest_date(date_quote, span, today) -> TimingExpression:
    text = normalize("NFKC", date_quote)
    for word, day in DAY_PART_DATES.items():
        text = text.replace(word, day)
    dates = date_references(text, span, today)
    timing: TimingExpression = {}
    if len(dates) == 1:
        timing["date"], timing["date_label"] = next(iter(dates.items()))
    elif not dates:
        references = list(DATE_REF.finditer(text))
        if len(references) == 1:
            reference = references[0]
            if reference["ordinal"] and 1 <= (ordinal := number(reference["ordinal"])) <= 3:
                timing.update(trip_day=ordinal, date_label=reference[0])
            elif reference["relative"]:
                offset = ("今天", "明天", "后天").index(reference["relative"])
                timing.update(date=str(today + timedelta(days=offset)), date_label=reference[0])
            elif reference["iso"]:
                try:
                    timing.update(date=str(date.fromisoformat(reference["iso"])), date_label=reference[0])
                except ValueError:
                    pass
    return timing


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
    if timing.period:
        if period_in_quote(timing.period, timing.quote):
            start, end = PERIOD_WINDOWS[timing.period]
            resolved.update(start=start, end=end, time_label=timing.period)
        else:
            rejected.append("period_not_in_quote")
    if timing.clock:
        if clock_grounded(timing.clock, spoken_clocks(timing.quote, text)):
            resolved.update(start=timing.clock, time_label=timing.clock)
            resolved.pop("end", None)
        else:
            rejected.append("clock_not_in_quote")
    return resolved, from_previous, rejected
