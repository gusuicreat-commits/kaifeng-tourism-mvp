import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from unicodedata import normalize


ClockWindow = tuple[str, str]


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


TIME_WORDS = (
    TimeWord(("早上", "上午"), ("08:00", "12:00"), free=("start", "12:00"),
             arrange_period="morning", arrange_defaults=ArrangeTime("half_day", "09:00"),
             show_period="morning", show_window=("00:00", "12:00")),
    TimeWord(("中午",), ("11:00", "14:00")),
    TimeWord(("下午",), ("12:00", "18:00"), free=("end", "12:00"),
             arrange_period="afternoon", arrange_defaults=ArrangeTime("half_day", "13:00"),
             show_period="afternoon", show_window=("12:00", "18:00")),
    TimeWord(("傍晚",), ("17:00", "19:30"), arrange_period="evening"),
    TimeWord(("晚上",), ("18:00", "22:00"), free=("end", "18:00"),
             arrange_period="evening", arrange_defaults=ArrangeTime("custom", "18:00", "21:30"),
             show_period="evening", show_window=("18:00", "24:00")),
    TimeWord(("夜里", "夜宵"), ("20:00", "24:00"), arrange_period="evening", show_period="evening"),
    TimeWord(("半天",), duration=("half_day", 240)),
    TimeWord(("一天", "全天"), free="free_days", arrange_period="day", arrange_defaults=ArrangeTime("day"),
             duration=("day", 720)),
    TimeWord(("整天", "一整天"), arrange_period="day"),
    TimeWord(("两小时",), duration=("2h", 120)),
)

WORDS = {word: row for row in TIME_WORDS for word in row.words}
PERIOD_WINDOWS = {word: row.window for word, row in WORDS.items() if row.window}
FREE_PERIODS = {word: row.free for word, row in WORDS.items() if isinstance(row.free, tuple)}
REST_WINDOWS = PERIOD_WINDOWS
ARRANGE_DEFAULTS = {row.arrange_period: row.arrange_defaults for row in TIME_WORDS if row.arrange_defaults}
ARRANGE_PERIOD_EVIDENCE = {
    "morning": {word: word for word in ("早上", "上午", "早晨", "今早", "明早")},
    "afternoon": {word: word for word in ("下午", "午后")},
    "evening": {"傍晚": "傍晚", "晚上": "晚上", "夜里": "夜里", "夜宵": "夜宵", "晚": "晚上", "夜": "晚上"},
    "day": {word: word for word, row in WORDS.items() if row.arrange_period == "day"},
}
DURATION_MINUTES = dict(row.duration for row in TIME_WORDS if row.duration)
DURATION_LABELS = {row.duration[0]: row.words[0] for row in TIME_WORDS if row.duration and not row.arrange_period}
SHOW_WINDOWS = {row.show_period: row.show_window for row in TIME_WORDS if row.show_window}
SHOW_WINDOW_HINT = "，".join(f"{row.words[-1]}为 {row.show_window[0]}–{row.show_window[1]}"
                            for row in TIME_WORDS if row.show_window)

_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
NONZERO = "一二两三四五六七八九"
NUMBER = rf"(?:[0-9]{{1,2}}|[{NONZERO}]?十[{NONZERO}]?|[零〇{NONZERO}])"


def number(text: str) -> int:
    if text.isascii():
        return int(text)
    if "十" in text:
        tens, units = text.split("十")
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(units, 0)
    return _DIGITS[text]


_RELATIVE_DAYS = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3,
                  "今早": 0, "今晚": 0, "今晨": 0, "明早": 1, "明晚": 1, "明晨": 1}
_WEEKDAYS = dict(zip("一二三四五六日天", (0, 1, 2, 3, 4, 5, 6, 6)))
DATE_REF = re.compile(
    r"(?<![上下这本每前后])(?<![上下这本每前后]个)(?:(?P<weekend>下个?周末|这个?周末|周末)"
    r"|(?P<week_prefix>下|这(?=周|星期)|本(?=周))?(?:周|星期|礼拜)(?P<weekday>[一二三四五六日天]))"
    r"|(?<!大)(?:(?P<relative>大后天|今天|明天|后天)|(?P<day_part>[今明][早晚晨]))"
    rf"|第\s*(?P<ordinal>{NUMBER})\s*[天日]|(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})"
    rf"|(?:(?:(?P<year>\d{{4}})年)?(?P<month>{NUMBER})月)?(?P<day>{NUMBER})[日号]"
)


def upcoming_date_span(today):
    return {"start_date": str(today), "end_date": str(today + timedelta(days=366))}


def _date_candidates(match, start, end, today, upcoming):
    if relative := match["relative"] or match["day_part"]:
        return [today + timedelta(days=_RELATIVE_DAYS[relative])]
    if match["ordinal"]:
        index = number(match["ordinal"])
        return [start + timedelta(days=index - 1)] if index and not upcoming else []
    if match["weekend"] or match["weekday"]:
        monday = today - timedelta(days=today.weekday())
        if weekend := match["weekend"]:
            monday += timedelta(days=7 if weekend.startswith("下") else 0)
            return [day for offset in (5, 6) if (day := monday + timedelta(days=offset)) >= today]
        weekday = _WEEKDAYS[match["weekday"]]
        if not match["week_prefix"]:
            return [today + timedelta(days=(weekday - today.weekday()) % 7)]
        day = monday + timedelta(days=weekday + (7 if match["week_prefix"] == "下" else 0))
        return [day] if day >= today else []
    if match["iso"] or match["year"]:
        try:
            return [date.fromisoformat(match["iso"])] if match["iso"] else [
                date(int(match["year"]), number(match["month"]), number(match["day"]))]
        except ValueError:
            return []
    day_number = number(match["day"])
    month = number(match["month"]) if match["month"] else None
    days = (start + timedelta(days=index) for index in range((end - start).days + 1))
    matches = (day for day in days if day.day == day_number and (month is None or day.month == month))
    if upcoming:
        first = next(matches, None)
        return [first] if first else []
    return matches


def resolve_date_words(text, span, today, *, upcoming=False):
    if not span:
        return {}
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date"))
    return {str(day): match[0] for match in DATE_REF.finditer(normalize("NFKC", text))
            for day in _date_candidates(match, start, end, today, upcoming) if start <= day <= end}
