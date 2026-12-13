from datetime import date
from unicodedata import normalize

from bianliang.assistant.contract import InterestTiming
from bianliang.time_words import ARRANGE_PERIOD_EVIDENCE, DATE_REF, PERIOD_WINDOWS, WORDS, number, resolve_date_words, upcoming_date_span
from bianliang.workspace.schemas import TimingExpression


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
            elif not span and (reference["weekday"] or reference["weekend"] or reference["relative"]):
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
