import re
from dataclasses import dataclass
from typing import Literal


ClockWindow = tuple[str, str]
ClockContext = Literal["standard", "daily", "interest_hint"]


@dataclass(frozen=True)
class ArrangeTime:
    duration: str
    start: str | None = None
    end: str | None = None


@dataclass(frozen=True)
class TimeWord:
    words: tuple[str, ...]
    window: ClockWindow | None = None
    free: tuple[Literal["start", "end"], str] | Literal["free_days"] | None = None
    arrange_period: str | None = None
    arrange_defaults: ArrangeTime | None = None
    duration: tuple[str, int] | None = None
    show_period: str | None = None
    show_window: ClockWindow | None = None
    clock_shift: Literal["morning", "noon", "afternoon", "evening"] | None = None
    clock_prefix: Literal["daily", "rest"] | None = None
    boundary_words: tuple[str, ...] | None = None
    interest_clock_hint: bool = False


TIME_WORDS = (
    TimeWord(("早上", "上午"), ("08:00", "12:00"), free=("start", "12:00"),
             arrange_period="morning", arrange_defaults=ArrangeTime("half_day", "09:00"),
             show_period="morning", show_window=("00:00", "12:00"),
             clock_shift="morning", clock_prefix="daily", boundary_words=("上午",)),
    TimeWord(("中午",), ("11:00", "14:00"), clock_shift="noon", clock_prefix="daily"),
    TimeWord(("下午",), ("12:00", "18:00"), free=("end", "12:00"),
             arrange_period="afternoon", arrange_defaults=ArrangeTime("half_day", "13:00"),
             show_period="afternoon", show_window=("12:00", "18:00"),
             clock_shift="afternoon", clock_prefix="daily"),
    TimeWord(("傍晚",), ("17:00", "19:30"), arrange_period="evening", clock_shift="afternoon", clock_prefix="rest"),
    TimeWord(("晚上",), ("18:00", "22:00"), free=("end", "18:00"),
             arrange_period="evening", arrange_defaults=ArrangeTime("custom", "18:00", "21:30"),
             show_period="evening", show_window=("18:00", "24:00"), clock_shift="evening", clock_prefix="daily"),
    TimeWord(("夜里", "夜宵"), ("20:00", "24:00"), arrange_period="evening", show_period="evening",
             clock_shift="afternoon"),
    TimeWord(("半天",), duration=("half_day", 240)),
    TimeWord(("一天", "全天"), free="free_days", arrange_period="day", arrange_defaults=ArrangeTime("day"),
             duration=("day", 720)),
    TimeWord(("整天", "一整天"), arrange_period="day"),
    TimeWord(("两小时",), duration=("2h", 120)),
    TimeWord(("夜市",), interest_clock_hint=True),
)

WORDS = {word: row for row in TIME_WORDS for word in row.words}
PERIOD_WINDOWS = {word: row.window for word, row in WORDS.items() if row.window}
FREE_PERIODS = {word: row.free for row in TIME_WORDS if isinstance(row.free, tuple)
                for word in row.boundary_words or row.words}
REST_WINDOWS = {word: row.window for row in TIME_WORDS if row.window and row.clock_prefix
                for word in row.boundary_words or row.words}
ARRANGE_DEFAULTS = {row.arrange_period: row.arrange_defaults for row in TIME_WORDS if row.arrange_defaults}
DURATION_MINUTES = dict(row.duration for row in TIME_WORDS if row.duration)
DURATION_LABELS = {row.duration[0]: row.words[0] for row in TIME_WORDS if row.duration and not row.arrange_period}
SHOW_WINDOWS = {row.show_period: row.show_window for row in TIME_WORDS if row.show_window}
SHOW_WINDOW_HINT = "，".join(f"{row.words[-1]}为 {row.show_window[0]}–{row.show_window[1]}"
                            for row in TIME_WORDS if row.show_window)
INTEREST_CLOCK_HINTS = tuple(word for word, row in WORDS.items() if row.interest_clock_hint)

_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
NONZERO = "一二两三四五六七八九"
NUMBER = rf"(?:[0-9]{{1,2}}|[{NONZERO}]?十[{NONZERO}]?|[零〇{NONZERO}])"
MIDNIGHT = "24:00"


def number(text: str) -> int:
    if text.isascii():
        return int(text)
    if "十" in text:
        tens, units = text.split("十")
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(units, 0)
    return _DIGITS[text]


def _clock_pattern(*, rest: bool = False) -> re.Pattern[str]:
    # Rest has historically recognized 傍晚 as a clock prefix, unlike daily-window quotes.
    periods = "|".join(word for word, row in WORDS.items() if row.clock_prefix == "daily" or (rest and row.clock_prefix))
    return re.compile(
        rf"(?<![0-9零〇{NONZERO}十百.])(?<![0-9]:)(?:(?P<period>{periods})\s*)?"
        rf"(?:(?P<hour>[0-9]{{1,2}}):(?P<minute>[0-9]{{2}})"
        rf"|(?P<spoken_hour>{NUMBER})点(?P<spoken_minute>半|一刻|三刻|{NUMBER}分)?)"
        rf"(?![0-9零〇{NONZERO}十百:])"
    )


CLOCK = _clock_pattern()
REST_CLOCK = _clock_pattern(rest=True)


def clock_value(hour: str | None, minute: str | None = None, *, period: str | None = None,
                context: ClockContext = "standard", text: str = "") -> str | None:
    if hour is None:
        return None
    hours = number(hour)
    if minute in ("半", "一刻", "三刻"):
        minutes = {"半": 30, "一刻": 15, "三刻": 45}[minute]
    else:
        minutes = number(minute.removesuffix("分")) if minute else 0
    rule = WORDS.get(period) if period else None
    shift = rule.clock_shift if rule else None
    if context != "interest_hint" and shift == "morning" and hours >= 12:
        return None
    if context != "interest_hint" and shift == "evening" and hours == 12:
        hours = 24
    elif 1 <= hours < 12 and (
        shift in ("afternoon", "evening") or (shift == "noon" and hours <= 2 and context != "daily")
        or (context == "interest_hint" and any(word in text for word in INTEREST_CLOCK_HINTS))
    ):
        hours += 12
    if minutes > 59 or hours > 24 or (hours == 24 and minutes != 0):
        return None
    return f"{hours:02d}:{minutes:02d}"


def clock_from_match(match: re.Match[str], *, period: str | None = None,
                     context: ClockContext = "daily", text: str = "") -> str | None:
    return clock_value(match["hour"] or match["spoken_hour"], match["minute"] or match["spoken_minute"],
                       period=period or match["period"], context=context, text=text)
