import re
from unicodedata import normalize

from pydantic import Field, ValidationError

from bianliang.requirements.errors import InvalidChange
from bianliang.requirements.fields import CalendarDate, ClockTime, EndTime, Rest, ValueModel

_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
_NONZERO = "一二两三四五六七八九"
_NUMBER = rf"(?:[0-9]{{1,2}}|[{_NONZERO}]?十[{_NONZERO}]?|[零〇{_NONZERO}])"


def _clock_pattern(periods):
    return re.compile(
        rf"(?<![0-9零〇{_NONZERO}十百.])(?<![0-9]:)(?:(?P<period>{periods})\s*)?"
        rf"(?:(?P<hour>[0-9]{{1,2}}):(?P<minute>[0-9]{{2}})"
        rf"|(?P<spoken_hour>{_NUMBER})点(?P<spoken_minute>半|一刻|三刻|{_NUMBER}分)?)"
        rf"(?![0-9零〇{_NONZERO}十百:])"
    )


_CLOCK = _clock_pattern("早上|上午|中午|下午|晚上")
_REST_CLOCK = _clock_pattern("早上|上午|中午|下午|傍晚|晚上")
_RANGE = re.compile(r"\s*(?:到|至|[-–—~～])\s*")
_ACTIONS = {"出发": "start", "开始": "start", "返回": "end", "回来": "end", "结束": "end"}
_ACTION = "|".join(_ACTIONS)
_AFTER_CLOCK = re.compile(rf"\s*({_ACTION})")
_BEFORE_CLOCK = re.compile(rf"({_ACTION})(?:时间)?\s*(?:改[为到成]|是|为|在|到|:)\s*$")
_FREE_PERIODS = {"上午": ("start", "12:00"), "下午": ("end", "12:00"), "晚上": ("end", "18:00")}
_UNSCHEDULED_ACTIONS = ("不用安排", "不用再安排", "不安排")
_FREE_ACTIONS = ("空出来", "自由活动", *_UNSCHEDULED_ACTIONS, "自己逛")
_FREE_PERIOD = re.compile(rf"(?P<period>{'|'.join(_FREE_PERIODS)})(?:(?!上午|下午|晚上|不|别|没)[^\W_]){{0,6}}?"
                          rf"(?P<action>{'|'.join(_FREE_ACTIONS)})")
_FREE_END = re.compile(r"[了吧啦]*(?=$|[，。；！？、,;!?])")
_DURATION_NUMBER = rf"(?:[0-9]+|{_NUMBER})"
_DURATION = re.compile(
    rf"(?<![0-9零〇{_NONZERO}十百千万.])(?:"
    rf"(?P<hours>{_DURATION_NUMBER})个?(?:(?P<before_half>半)小时|小时(?:(?P<after_half>半)|(?P<extra>{_DURATION_NUMBER})分钟)?)"
    rf"|(?P<half>半)个?小时|(?P<minutes>{_DURATION_NUMBER})分钟)"
)


def _number(text: str) -> int:
    if text.isascii():
        return int(text)
    if "十" in text:
        tens, units = text.split("十")
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(units, 0)
    return _DIGITS[text]


def quoted_party(value, message):
    if not isinstance(value, dict) or not isinstance(value.get("breakdown"), dict):
        return value
    names = {"adult": "成年人|成人|大人", "child": "儿童|小孩子|小孩|孩子|小朋友|娃",
             "senior": "老年人|老人|长者", "student": "学生|大学生"}
    text = normalize("NFKC", "".join(message.split()))
    for group, count in value["breakdown"].items():
        if count is None or group not in names:
            continue
        number_first = rf"(?<![\d{_NONZERO}十百])({_NUMBER}|俩)(?:个|名|位)?(?:{names[group]})"
        role_first = rf"(?:{names[group]})[:：]?({_NUMBER}|俩)(?:个|名|位|人)?(?=$|[，。；、,;和与])"
        mentions = re.findall(number_first, text) + re.findall(role_first, text)
        if not any((2 if mention == "俩" else _number(mention)) == count for mention in mentions):
            return {key: entry for key, entry in value.items() if key != "breakdown"}
    return value


def _clock_value(match: re.Match[str], *, period: str | None = None) -> str | None:
    period = period or match["period"]
    hour = _number(match["hour"] or match["spoken_hour"])
    minute = int(match["minute"] or 0)
    if spoken := match["spoken_minute"]:
        minute = _number(spoken[:-1]) if spoken.endswith("分") else {"半": 30, "一刻": 15, "三刻": 45}[spoken]
    if period == "晚上" and hour == 12:
        hour = 24
    elif period in ("下午", "傍晚", "晚上") and 1 <= hour < 12:
        hour += 12
    if period in ("上午", "早上") and hour >= 12:
        return None
    if minute > 59 or hour > 24 or (hour == 24 and minute != 0):
        return None
    return f"{hour:02d}:{minute:02d}"


def clock_times_in_quote(quote: str, message: str | None = None, *, free_period: dict[str, str] | None = None,
                         arrange_return: bool = False) -> dict[str, set[str]]:
    quote = normalize("NFKC", "".join(quote.split()))
    text = normalize("NFKC", "".join(message.split())) if message is not None else quote
    quote_spans = [occurrence.span() for occurrence in re.finditer(re.escape(quote), text)]
    matches = list(_CLOCK.finditer(text))
    times: dict[str, set[str]] = {"start": set(), "end": set()}
    for edge, boundary in (free_period or {}).items():
        times[edge].add(boundary)
    for index, match in enumerate(matches):
        if not any(start <= match.start() and match.end() <= end for start, end in quote_spans):
            continue
        deadline = arrange_return and re.match(r"(?:以?前)?(?:回来|返回|结束)", text[match.end():])
        period = match["period"]
        if deadline and match["spoken_hour"] and not period and index:
            previous = matches[index - 1]
            if (re.fullmatch(r"(?:出发|开始)[,，、]?", text[previous.end():match.start()])
                    and any(start <= previous.start() and match.end() <= end for start, end in quote_spans)):
                period = previous["period"]
        clock = _clock_value(match, period=period)
        if clock is None:
            continue
        if deadline or index and _RANGE.fullmatch(text[matches[index - 1].end():match.start()]):
            times["end"].add(clock)
        elif index + 1 < len(matches) and _RANGE.fullmatch(text[match.end():matches[index + 1].start()]):
            times["start"].add(clock)
        elif action := _AFTER_CLOCK.match(text, match.end()) or _BEFORE_CLOCK.search(text[:match.start()]):
            times[_ACTIONS[action[1]]].add(clock)
        else:
            times["start"].add(clock)
            times["end"].add(clock)
    return times


def quoted_free_periods(quote, message, span, today):
    from bianliang.workflow.interest_timing import DATE_REF, date_references

    fragment = normalize("NFKC", "".join(quote.split()))
    text = normalize("NFKC", "".join((message if message is not None else quote).split()))
    spans = [match.span() for match in re.finditer(re.escape(fragment), text)]
    periods = {}
    for reference in DATE_REF.finditer(text):
        period = _FREE_PERIOD.match(text, reference.end())
        if not period or not any(start <= period.start() and period.end() <= end for start, end in spans):
            continue
        if (period["action"] in _UNSCHEDULED_ACTIONS and not _FREE_END.match(text, period.end())
                and not text.startswith(_FREE_ACTIONS, period.end())):
            continue
        dates = date_references(reference[0], span, today)
        if len(dates) == 1:
            edge, boundary = _FREE_PERIODS[period["period"]]
            periods.setdefault(next(iter(dates)), {})[edge] = boundary
    return periods


def quoted_durations(text):
    durations = set()
    for match in _DURATION.finditer(text):
        hours = _number(match["hours"]) if match["hours"] else 0
        minutes = _number(match["minutes"] or match["extra"] or "0")
        if any(match[key] for key in ("half", "before_half", "after_half")):
            minutes += 30
        durations.add(hours * 60 + minutes)
    return durations


def rest_clocks(text):
    clocks = set()
    previous = None
    for match in _REST_CLOCK.finditer(text):
        period = match["period"]
        if not period and previous and _RANGE.fullmatch(text[previous.end():match.start()]):
            period = previous["period"]
        if period == "中午" and _number(match["hour"] or match["spoken_hour"]) in (1, 2):
            period = "下午"
        if clock := _clock_value(match, period=period):
            clocks.add(clock)
        previous = match
    return clocks


def retain_quoted_rest(proposed, text):
    from bianliang.workflow.interest_timing import PERIODS

    try:
        proposed = Rest.model_validate(proposed).model_dump(mode="json")
    except ValidationError as error:
        raise InvalidChange("invalid_value") from error
    text = normalize("NFKC", "".join(text.split()))
    starts = ends = rest_clocks(text)
    for period in ("上午", "中午", "下午", "傍晚", "晚上"):
        if period in text:
            start, end = PERIODS[period]
            starts = starts | {start}
            ends = ends | {end}
    durations = quoted_durations(text)
    windows = [window for window in proposed["windows"] if window["start"] in starts
               and window["end"] in ends and window["duration_min"] in durations]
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
    times = clock_times_in_quote(quote, message)
    free_periods = free_periods or {}
    old_default, old_overrides = previous["default"], previous["overrides"]
    grounded_default = {edge: clock for edge, clock in proposed.get("default", {}).items() if clock in times[edge]}
    grounded_overrides = {}
    for day, window in proposed.get("overrides", {}).items():
        day_times = clock_times_in_quote(quote, message, free_period=free_periods[day]) if day in free_periods else times
        grounded_overrides[day] = {edge: clock for edge, clock in window.items() if clock in day_times[edge]}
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
