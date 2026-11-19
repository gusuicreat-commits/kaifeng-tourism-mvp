import re
from datetime import date, timedelta
from unicodedata import normalize

from bianliang.workflow.time_quotes import _CLOCK, _NUMBER, _clock_value, _number


PERIODS = {
    "早上": ("08:00", "12:00"), "上午": ("08:00", "12:00"), "中午": ("11:00", "14:00"),
    "下午": ("12:00", "18:00"), "傍晚": ("17:00", "19:30"), "晚上": ("18:00", "22:00"),
    "夜里": ("20:00", "24:00"), "夜宵": ("20:00", "24:00"),
}
DATE_REF = re.compile(
    rf"(?P<relative>今天|明天|后天)|第\s*(?P<ordinal>{_NUMBER})\s*[天日]"
    rf"|(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})|(?:(?P<month>{_NUMBER})月)?(?P<day>{_NUMBER})[日号]"
)
CLAUSE = re.compile(r"[，。；！？、,;!?\n]")


def has_timing_reference(message):
    text = normalize("NFKC", message)
    return bool(DATE_REF.search(text) or any(word in text for word in PERIODS) or _CLOCK.search(text))


def timing_qualifier(fragment):
    text = fragment.strip()
    reference = DATE_REF.match(text)
    remainder = text[reference.end():].strip() if reference else text
    return bool((reference and not remainder) or remainder in PERIODS or _CLOCK.fullmatch(remainder))


def date_references(text, span, today):
    if not span:
        return {}
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date"))
    result = {}
    for match in DATE_REF.finditer(normalize("NFKC", text)):
        if match["relative"]:
            candidates = [today + timedelta(days=("今天", "明天", "后天").index(match["relative"]))]
        elif match["ordinal"]:
            index = _number(match["ordinal"])
            candidates = [start + timedelta(days=index - 1)] if index else []
        elif match["iso"]:
            try:
                candidates = [date.fromisoformat(match["iso"])]
            except ValueError:
                candidates = []
        else:
            candidates = [day for index in range((end - start).days + 1)
                          if (day := start + timedelta(days=index)).day == _number(match["day"])
                          and (not match["month"] or day.month == _number(match["month"]))]
        for candidate in candidates:
            if start <= candidate <= end:
                result[str(candidate)] = match[0]
    return result


def interest_timing(message, quote, span, today):
    text, fragment = (normalize("NFKC", part) for part in (message, quote))
    clauses = CLAUSE.split(text)
    positions = [index for index, part in enumerate(clauses) if fragment in part]
    text = clauses[positions[0]] if len(positions) == 1 else fragment
    if len(positions) == 1:
        index = positions[0]
        if index > 0 and timing_qualifier(clauses[index - 1]):
            text = f"{clauses[index - 1]} {text}"
        elif (index + 1 < len(clauses) and not any(part.strip() for part in clauses[index + 2:])
              and timing_qualifier(clauses[index + 1])):
            text = f"{text} {clauses[index + 1]}"
    dates = date_references(text, span, today)
    period = next((word for word in PERIODS if word in text), None)
    clocks = [match for match in _CLOCK.finditer(text) if _clock_value(match) not in (None, "24:00")]
    timing = {}
    if len(dates) == 1:
        timing["date"], timing["date_label"] = next(iter(dates.items()))
    elif not dates:
        references = list(DATE_REF.finditer(text))
        if len(references) == 1:
            reference = references[0]
            if reference["ordinal"] and 1 <= (ordinal := _number(reference["ordinal"])) <= 3:
                timing.update(trip_day=ordinal, date_label=reference[0])
            elif reference["relative"]:
                offset = ("今天", "明天", "后天").index(reference["relative"])
                timing.update(date=str(today + timedelta(days=offset)), date_label=reference[0])
            elif reference["iso"]:
                try:
                    timing.update(date=str(date.fromisoformat(reference["iso"])), date_label=reference[0])
                except ValueError:
                    pass
    if len(clocks) == 1:
        match = clocks[0]
        clock = _clock_value(match)
        hour = int(clock[:2])
        if not match["period"] and 1 <= hour < 12 and (period in ("下午", "傍晚", "晚上", "夜里", "夜宵")
                or "夜市" in text or (period == "中午" and hour <= 2)):
            clock = f"{hour + 12:02d}{clock[2:]}"
        timing.update(start=clock, time_label=clock)
    elif period and not clocks:
        start, end = PERIODS[period]
        timing.update(start=start, end=end, time_label=period)
    return timing
