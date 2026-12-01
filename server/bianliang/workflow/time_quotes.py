import re
from datetime import date, timedelta
from unicodedata import normalize

from pydantic import Field, ValidationError

from bianliang.requirements.errors import InvalidChange
from bianliang.requirements.fields import CalendarDate, ClockTime, EndTime, Rest, ValueModel
from bianliang.time_words import FREE_PERIODS, NONZERO, NUMBER, REST_WINDOWS, number
from bianliang.workflow.budget import quoted
from bianliang.workflow.interest_timing import DATE_REF, date_references

_CLOCK_WIDTH = str.maketrans("０１２３４５６７８９：．", "0123456789:.")
_NUMERALS = f"0-9零〇{NONZERO}十百千万"
_FRACTIONS = {"半": 30, "一刻": 15, "三刻": 45}
_SPOKEN_CLOCK = re.compile(
    rf"(?<![{_NUMERALS}.])(?<![0-9]:)(?P<hour>{NUMBER})"
    rf"(?::(?P<minute>[0-9]{{2}})|[点时](?:(?P<fraction>半|一刻|三刻)|(?P<minutes>[零〇][{NONZERO}0-9]|{NUMBER})分)?)"
    rf"(?![{_NUMERALS}:])"
)
_DURATION_NUMBER = rf"(?:[0-9]+|{NUMBER})"
_DURATION = re.compile(
    rf"(?<![0-9零〇{NONZERO}十百千万.])(?:"
    rf"(?P<hours>{_DURATION_NUMBER})个?(?:(?P<before_half>半)小时|小时(?:(?P<after_half>半)|(?P<extra>{_DURATION_NUMBER})分钟)?)"
    rf"|(?P<half>半)个?小时|(?P<minutes>{_DURATION_NUMBER})分钟)"
)


def quoted_party(value, message):
    if not isinstance(value, dict) or not isinstance(value.get("breakdown"), dict):
        return value
    names = {"adult": "成年人|成人|大人", "child": "儿童|小孩子|小孩|孩子|小朋友|娃",
             "senior": "老年人|老人|长者", "student": "学生|大学生"}
    text = normalize("NFKC", "".join(message.split()))
    for group, count in value["breakdown"].items():
        if count is None or group not in names:
            continue
        number_first = rf"(?<![\d{NONZERO}十百])({NUMBER}|俩)(?:个|名|位)?(?:{names[group]})"
        role_first = rf"(?:{names[group]})[:：]?({NUMBER}|俩)(?:个|名|位|人)?(?=$|[，。；、,;和与])"
        mentions = re.findall(number_first, text) + re.findall(role_first, text)
        if not any((2 if mention == "俩" else number(mention)) == count for mention in mentions):
            return {key: entry for key, entry in value.items() if key != "breakdown"}
    return value


def spoken_clocks(quote: str, message: str) -> set[tuple[int, int]]:
    fragment = "".join(quote.split())
    text = "".join(message.split())
    if not fragment or fragment not in text:
        return set()
    spans = [match.span() for match in re.finditer(re.escape(fragment), text)]
    clocks = set()
    for match in _SPOKEN_CLOCK.finditer(text.translate(_CLOCK_WIDTH)):
        if not any(start <= match.start() and match.end() <= end for start, end in spans):
            continue
        hour = number(match["hour"])
        if match["fraction"]:
            minute = _FRACTIONS[match["fraction"]]
        else:
            minute = number((match["minute"] or match["minutes"] or "0").lstrip("零〇") or "0")
        if (hour < 24 and minute < 60) or (hour, minute) == (24, 0):
            clocks.add((hour % 12, minute))
    return clocks


def clock_grounded(clock: str | None, spoken: set[tuple[int, int]]) -> bool:
    if clock is None:
        return False
    hour, minute = map(int, clock.split(":"))
    return (hour % 12, minute) in spoken


def _free_period_dates(reference, span, today):
    if span:
        return set(date_references(reference[0], span, today))
    explicit = reference["iso"]
    if reference["month"] and (year := re.search(r"(?<!\d)(\d{4})年$", reference.string[:reference.start()])):
        explicit = f"{year[1]}-{number(reference['month']):02d}-{number(reference['day']):02d}"
    if explicit:
        try:
            return {date.fromisoformat(explicit).isoformat()}
        except ValueError:
            return set()
    if not (reference["relative"] or reference["month"]):
        return set()
    upcoming = {"start_date": str(today), "end_date": str(today + timedelta(days=366))}
    first = next(iter(date_references(reference[0], upcoming, today)), None)
    return {first} if first else set()


def quoted_free_periods(quote, message, span, today):
    if not quoted(quote, message):
        return {}
    fragment = "".join(quote.split())
    text = "".join(message.split())
    references = list(DATE_REF.finditer(text.translate(_CLOCK_WIDTH)))
    periods = {}
    for occurrence in re.finditer(re.escape(fragment), text):
        dates_in_quote = [ref for ref in references if ref.end() == occurrence.start()
                          or occurrence.start() <= ref.start() and ref.end() <= occurrence.end()]
        for index, reference in enumerate(dates_in_quote):
            start = reference.end() if index else occurrence.start()
            end = dates_in_quote[index + 1].start() if index + 1 < len(dates_in_quote) else occurrence.end()
            day_text = text[start:end]
            spoken = spoken_clocks(day_text, message)
            boundaries = {boundary for word, boundary in FREE_PERIODS.items()
                          if word in day_text and not clock_grounded(boundary[1], spoken)}
            dates = _free_period_dates(reference, span, today)
            if boundaries and len(dates) == 1:
                periods.setdefault(next(iter(dates)), set()).update(boundaries)
    return periods


def quoted_durations(text):
    durations = set()
    for match in _DURATION.finditer(text):
        hours = number(match["hours"]) if match["hours"] else 0
        minutes = number(match["minutes"] or match["extra"] or "0")
        if any(match[key] for key in ("half", "before_half", "after_half")):
            minutes += 30
        durations.add(hours * 60 + minutes)
    return durations


def retain_quoted_rest(proposed, quote, message=None):
    try:
        proposed = Rest.model_validate(proposed).model_dump(mode="json")
    except ValidationError as error:
        raise InvalidChange("invalid_value") from error
    message = quote if message is None else message
    spoken = spoken_clocks(quote, message)
    text = normalize("NFKC", "".join(quote.split())) if quoted(quote, message) else ""
    boundaries = [window for period, window in REST_WINDOWS.items() if period in text]
    durations = quoted_durations(text)
    windows = [window for window in proposed["windows"] if window["duration_min"] in durations
               and (clock_grounded(window["start"], spoken) or any(window["start"] == start for start, _ in boundaries))
               and (clock_grounded(window["end"], spoken) or any(window["end"] == end for _, end in boundaries))]
    return {**proposed, "windows": windows}, len(windows) != len(proposed["windows"])


class TimedEdges(ValueModel):
    start: ClockTime | None = None
    end: EndTime | None = None


class ProposedDayWindows(ValueModel):
    default: TimedEdges = Field(default_factory=TimedEdges)
    overrides: dict[CalendarDate, TimedEdges] = Field(default_factory=dict)


def retain_quoted_day_windows(previous, proposed, quote, message=None, *, free_periods=None):
    try:
        proposed = ProposedDayWindows.model_validate(proposed).model_dump(mode="json", exclude_none=True, exclude_unset=True)
    except ValidationError as error:
        raise InvalidChange("invalid_value") from error
    spoken = spoken_clocks(quote, message if message is not None else quote)
    free_periods = free_periods or {}
    old_default, old_overrides = previous["default"], previous["overrides"]
    grounded_default = {edge: clock for edge, clock in proposed.get("default", {}).items() if clock_grounded(clock, spoken)}
    grounded_overrides = {}
    for day, window in proposed.get("overrides", {}).items():
        grounded_overrides[day] = {edge: clock for edge, clock in window.items()
                                   if clock_grounded(clock, spoken) or (edge, clock) in free_periods.get(day, ())}
    if not grounded_default and not any(grounded_overrides.values()):
        raise InvalidChange("time_not_in_quote")
    default = {**old_default, **grounded_default}
    overrides = dict(old_overrides)
    for day, window in grounded_overrides.items():
        if window:
            overrides[day] = {**old_overrides.get(day, old_default), **window}
    if "overrides" in proposed:
        for day in old_overrides.keys() - grounded_overrides.keys():
            if old_overrides[day] != default and {**old_overrides[day], **grounded_default} == default:
                overrides.pop(day)
    inherited = [
        {"date": day, "edge": "end" if "start" in window else "start"}
        for day, window in {None: grounded_default, **grounded_overrides}.items() if len(window) == 1
    ]
    return {"default": default, "overrides": overrides}, inherited
