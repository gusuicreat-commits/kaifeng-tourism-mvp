import re
from unicodedata import normalize

from pydantic import Field, ValidationError

from bianliang.requirements.errors import InvalidChange
from bianliang.requirements.fields import CalendarDate, ClockTime, EndTime, ValueModel

_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
_NONZERO = "一二两三四五六七八九"
_NUMBER = rf"(?:[0-9]{{1,2}}|[{_NONZERO}]?十[{_NONZERO}]?|[零〇{_NONZERO}])"
_CLOCK = re.compile(
    rf"(?<![0-9零〇{_NONZERO}十百.])(?<![0-9]:)(?:(?P<period>早上|上午|中午|下午|晚上)\s*)?"
    rf"(?:(?P<hour>[0-9]{{1,2}}):(?P<minute>[0-9]{{2}})"
    rf"|(?P<spoken_hour>{_NUMBER})点(?P<spoken_minute>半|一刻|三刻|{_NUMBER}分)?)"
    rf"(?![0-9零〇{_NONZERO}十百:])"
)
_RANGE = re.compile(r"\s*(?:到|至|[-–—~～])\s*")
_ACTIONS = {"出发": "start", "开始": "start", "返回": "end", "回来": "end", "结束": "end"}
_ACTION = "|".join(_ACTIONS)
_AFTER_CLOCK = re.compile(rf"\s*({_ACTION})")
_BEFORE_CLOCK = re.compile(rf"({_ACTION})(?:时间)?\s*(?:改[为到成]|是|为|在|到|:)\s*$")


def _number(text: str) -> int:
    if text.isascii():
        return int(text)
    if "十" in text:
        tens, units = text.split("十")
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(units, 0)
    return _DIGITS[text]


def _clock_value(match: re.Match[str]) -> str | None:
    hour = _number(match["hour"] or match["spoken_hour"])
    minute = int(match["minute"] or 0)
    if spoken := match["spoken_minute"]:
        minute = _number(spoken[:-1]) if spoken.endswith("分") else {"半": 30, "一刻": 15, "三刻": 45}[spoken]
    if match["period"] == "晚上" and hour == 12:
        hour = 24
    elif match["period"] in ("下午", "晚上") and 1 <= hour < 12:
        hour += 12
    if match["period"] in ("上午", "早上") and hour >= 12:
        return None
    if minute > 59 or hour > 24 or (hour == 24 and minute != 0):
        return None
    return f"{hour:02d}:{minute:02d}"


def clock_times_in_quote(quote: str, message: str | None = None) -> dict[str, set[str]]:
    quote = normalize("NFKC", "".join(quote.split()))
    text = normalize("NFKC", "".join(message.split())) if message is not None else quote
    quote_spans = [occurrence.span() for occurrence in re.finditer(re.escape(quote), text)]
    matches = list(_CLOCK.finditer(text))
    times: dict[str, set[str]] = {"start": set(), "end": set()}
    for index, match in enumerate(matches):
        if not any(start <= match.start() and match.end() <= end for start, end in quote_spans):
            continue
        clock = _clock_value(match)
        if clock is None:
            continue
        if index and _RANGE.fullmatch(text[matches[index - 1].end():match.start()]):
            times["end"].add(clock)
        elif index + 1 < len(matches) and _RANGE.fullmatch(text[match.end():matches[index + 1].start()]):
            times["start"].add(clock)
        elif action := _AFTER_CLOCK.match(text, match.end()) or _BEFORE_CLOCK.search(text[:match.start()]):
            times[_ACTIONS[action[1]]].add(clock)
        else:
            times["start"].add(clock)
            times["end"].add(clock)
    return times


class TimedEdges(ValueModel):
    start: ClockTime | None = None
    end: EndTime | None = None


class ProposedDayWindows(ValueModel):
    default: TimedEdges = Field(default_factory=TimedEdges)
    overrides: dict[CalendarDate, TimedEdges] = Field(default_factory=dict)


def retain_quoted_day_windows(previous: dict, proposed, quote: str, message: str | None = None) -> tuple[dict, list[dict]]:
    try:
        proposed = ProposedDayWindows.model_validate(proposed).model_dump(mode="json", exclude_none=True, exclude_unset=True)
    except ValidationError as error:
        raise InvalidChange("invalid_value") from error
    times = clock_times_in_quote(quote, message)
    old_default, old_overrides = previous["default"], previous["overrides"]
    grounded_default = {edge: clock for edge, clock in proposed.get("default", {}).items() if clock in times[edge]}
    grounded_overrides = {
        day: {edge: clock for edge, clock in window.items() if clock in times[edge]}
        for day, window in proposed.get("overrides", {}).items()
    }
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
