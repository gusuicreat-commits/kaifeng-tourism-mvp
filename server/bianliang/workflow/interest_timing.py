import re
from datetime import date, timedelta
from unicodedata import normalize

from bianliang.assistant.contract import InterestTiming
from bianliang.time_words import ARRANGE_PERIOD_EVIDENCE, DATE_REF, NUMBER, PERIOD_WINDOWS, WORDS, number, resolve_date_words, upcoming_date_span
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
_NOTE_CLAUSES = re.compile(r"[，。；！？,.;!?\n]")
_NOTE_PERIOD_WORDS = re.compile("|".join(sorted(NOTE_PERIODS, key=len, reverse=True)))
_NOTE_NEGATIONS = re.compile(r"不|别|没|勿|避免|避开|除了|以外|之外")
_NOT_NEGATIONS = re.compile(r"特别|不错")
# 整条备注里只要有“别去”“不吃”这类否定，或相对今天、相对本周的说法，就不问。
_NOTE_REFUSALS = re.compile(r"(?:不|别|没|勿)(?:要|想|用|能|再|会|打算|必){0,3}(?:去|来|吃|安排|排在)|(?:去|来|吃|排)不(?:了|成|到)"
                            r"|(?:不|别)(?:给我|帮我|给|帮)|避开|避免|勿")
_NOTE_RELATIVE = re.compile(r"(?<![早晚])[上下这本]个?(?:周|星期|礼拜|月)|周末|昨天|前天|今天|明天|后天|[今明昨次][早晚晨天日]|[去今明前后]年")
# 门牌号、楼层、窗口号这类“号”（如“中山路115号”）不是日期，日期前紧挨着这些字时整条不问。
_NOT_DATE_BEFORE = re.compile(r"[0-9路街巷道楼层室门栋区窗号]$")
_NOT_DATE_AFTER = re.compile(r"门|楼|线|窗|口|馆|厅|院|台|房|车|位|桌|柜")
_NOTE_CLOCK = re.compile(rf"(?:[0-9]{{1,2}}|{NUMBER})(?:点|时|:[0-9]{{2}})")
# 备注太长时不做识别，这么长的备注多半不是在说什么时候去。
_NOTE_LIMIT = 200
# “15、16号”“第一或第二天”“周五、六”这类共用一个单位的并列日期，只能认出后一个，整条不问。
_LIST_JOINERS = r"(?:[、,，和或与跟至到~/\-]|或者|还是)"
_NOTE_DATE_LISTS = re.compile(rf"(?:[0-9]{{1,2}}|{NUMBER}){_LIST_JOINERS}第?(?:[0-9]{{1,2}}|{NUMBER})[号日天]"
                              rf"|(?:周|星期|礼拜)[一二三四五六日天]{_LIST_JOINERS}?[二三四五六日天](?!早)")


def _bare_day(reference) -> bool:
    """只写了“15号”这类日子、没写月份的日期，才可能其实是门牌号、楼号。"""
    return bool(reference["day"]) and not (reference["month"] or reference["iso"] or reference["year"])


def _note_date(reference, span) -> TimingExpression:
    """备注里的日期只认行程里的第几天、行程范围内的星期和日期，或写明年份的日期；相对今天的说法一律不认。"""
    label = reference[0]
    if reference["relative"] or reference["day_part"] or reference["weekend"] or reference["week_prefix"]:
        return {}
    start, end = (date.fromisoformat(span[key]) for key in ("start_date", "end_date")) if span else (None, None)
    if reference["ordinal"]:
        # 第几天始终跟着出发日期走：存第几天，规划时再换算成日期，行程改期后不会错位。
        index = number(reference["ordinal"])
        if not 1 <= index <= 3 or (start and index - 1 > (end - start).days):
            return {}
        return {"trip_day": index, "date_label": label}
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
    from bianliang.workflow.time_quotes import spoken_clocks

    note = normalize("NFKC", note or "")
    if len(note) > _NOTE_LIMIT:
        return None
    # 换行也是分句，先换成句号再去掉空白。
    text = _NOT_NEGATIONS.sub("", "".join(note.replace("\n", "。").split()))
    if _NOTE_REFUSALS.search(text) or _NOTE_RELATIVE.search(text) or _NOTE_DATE_LISTS.search(text):
        return None
    # 写了几点（如“早上7点前吃完”“8:30前到”）时只按时段排会和原意冲突，钟点暂不认，整条不问。
    if spoken_clocks(text, text) or _NOTE_CLOCK.search(text):
        return None
    periods, dates, fragments, together = [], [], [], False
    for clause in filter(None, _NOTE_CLAUSES.split(text)):
        references = list(DATE_REF.finditer(clause))
        if any(_bare_day(reference) and (_NOT_DATE_BEFORE.search(clause[max(0, reference.start() - 1):reference.start()])
                                         or _NOT_DATE_AFTER.match(clause, reference.end())) for reference in references):
            return None
        # 日期说法里的字（如“周一早上”的“一早”）不再算时段词。
        masked = clause
        for reference in references:
            masked = masked[:reference.start()] + "#" * len(reference[0]) + masked[reference.end():]
        found = [(match.start(), match[0]) for match in _NOTE_PERIOD_WORDS.finditer(masked)]
        if (found or references) and _NOTE_NEGATIONS.search(clause):
            return None
        periods += [NOTE_PERIODS[word] for _, word in found]
        dates += references
        together |= bool(found and references)
        fragments += sorted([(reference.start(), reference[0]) for reference in references] + found)
    windows = {PERIOD_WINDOWS[period] for period in periods}
    if len(windows) > 1 or len({reference[0] for reference in dates}) > 1 or not (periods or dates):
        return None
    # 日期和时段分在两句里（如“晚上去，第二天返程”）说不准是不是一回事，不问。
    if periods and dates and not together:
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
