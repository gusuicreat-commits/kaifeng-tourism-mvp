from unicodedata import normalize

from pydantic import ValidationError
from sqlalchemy import select

from bianliang.arrange.inputs import Conditions, Preview
from bianliang.assistant.contract import ArrangeRequest
from bianliang.requirements.errors import RequirementError
from bianliang.requirements.service import current_document
from bianliang.time_words import (
    ARRANGE_DEFAULTS, ARRANGE_PERIOD_EVIDENCE, DATE_REF, DURATION_LABELS, DURATION_MINUTES,
    resolve_date_words, upcoming_date_span,
)
from bianliang.workflow.budget import quoted
from bianliang.workflow.gaps import BEFORE_DEPARTURE
from bianliang.workflow.replanning import local_time
from bianliang.workflow.time_quotes import clock_grounded, quoted_durations, spoken_clocks
from bianliang.workspace.models import BasketItem


def grounded_date(request, message, span, today):
    date_quote = request.date_quote
    if date_quote is None:
        date_quote = {"today": "今天", "tomorrow": "明天"}.get(request.day_ref)
        if date_quote is None:
            return None, "" if request.day_ref or request.date is not None else None
    if not quoted(date_quote, message):
        return None, date_quote
    text = normalize("NFKC", "".join(date_quote.split()))
    matches = list(DATE_REF.finditer(text))
    # 周日过滤掉已过去的周六后，周末仍不是游客指定的单日。
    if matches and all(match["weekend"] for match in matches):
        return None, date_quote
    tokens = {match[0] for match in DATE_REF.finditer(normalize("NFKC", "".join(message.split())))}
    if any(match[0] not in tokens for match in matches):
        return None, date_quote
    if any(match["ordinal"] for match in matches) or (span and any(match["day"] and not match["month"] for match in matches)):
        dates = resolve_date_words(text, span, today)
    else:
        dates = resolve_date_words(text, upcoming_date_span(today), today, upcoming=True)
    return (next(iter(dates)), date_quote) if len(dates) == 1 else (None, date_quote)


def quoted_window_times(day_windows, message):
    clocks = {}
    for change in day_windows:
        window = change.value.get("default", {})
        overrides = change.value.get("overrides", {})
        if not any(window.values()) and len(overrides) == 1:
            window = next(iter(overrides.values()))
        spoken = spoken_clocks(change.quote, message)
        clocks.update({edge: clock for edge, clock in window.items() if clock_grounded(clock, spoken)})
    return clocks


def time_inputs(request, quote, message, *, fallback_times=None):
    inputs, heard = {}, []
    spoken = spoken_clocks(quote, message)
    quote = normalize("NFKC", "".join(quote.split())) if quoted(quote, message) else ""
    now = request.now and any(term in quote for term in ("现在", "马上", "这就"))
    if now:
        inputs["departure"] = "now"
        heard.append("现在出发")
    period_text = DATE_REF.sub(lambda match: match[0] if match["day_part"] else "", quote)
    word = next((label for evidence, label in ARRANGE_PERIOD_EVIDENCE.get(request.period, {}).items()
                 if evidence in period_text), None)
    if word:
        defaults = ARRANGE_DEFAULTS[request.period]
        inputs["duration"] = defaults.duration
        if defaults.start and not now:
            inputs["start"] = defaults.start
        if defaults.end:
            inputs["end"] = defaults.end
    if request.duration == "2h" and DURATION_MINUTES["2h"] in quoted_durations(quote.replace("钟头", "小时")):
        inputs["duration"] = "2h"
        inputs.pop("end", None)
    if request.duration == "half_day" and DURATION_LABELS["half_day"] in quote:
        inputs["duration"] = "half_day"
        inputs.pop("end", None)
    fallback_times = fallback_times or {}
    start = request.start if clock_grounded(request.start, spoken) else None
    end = request.end if clock_grounded(request.end, spoken) else None
    if request.start is None:
        start = fallback_times.get("start")
    if request.end is None:
        end = fallback_times.get("end")
    if now:
        start = None
    if start:
        inputs["start"] = start
    if end:
        inputs.update(end=end, duration="custom")
    duration = inputs.get("duration")
    duration_label = DURATION_LABELS.get(duration)
    if request.period == "day" and duration == "day":
        heard.append(word)
    elif word and not now and request.period != "day":
        heard.append(f"{word}（{duration_label}）" if duration_label else word)
    elif duration_label:
        heard.append(duration_label)
    if start:
        heard.append(f"{start} 出发")
    if end:
        heard.append(f"{end} 结束")
    return inputs, heard


def arrange_eligible(session, trip, *, priority_changes=None):
    if trip.lifecycle not in BEFORE_DEPARTURE or trip.current_itinerary_version_id is not None:
        return False
    target_priorities = ("must", "want")
    if priority_changes and any(priority in target_priorities for priority in priority_changes.values()):
        return False
    target = select(BasketItem.item_id).where(
        BasketItem.trip_id == trip.trip_id, BasketItem.removed_at.is_(None), BasketItem.priority.in_(target_priorities),
    )
    if priority_changes:
        target = target.where(BasketItem.item_id.not_in(tuple(priority_changes)))
    return session.scalar(target.limit(1)) is None


# 多天的已存日期只认说了整段的原话（“12.29到12.30”“两天”），单说其中一天（“12.30下午”）仍让游客在卡上选。
SPAN_WORDS = ("到", "至", "~", "～", "—", "两天", "三天")  # 不收“-”：“12-30”是单日写法


def saved_dates_heard(saved):
    first, last = (f"{int(day[5:7])}月{int(day[8:])}日" for day in (saved["start_date"], saved["end_date"]))
    return first if first == last else f"{first}至{last}"


def arrange_card_if_eligible(session, trip, request, message, *, now, day_windows=(), dates_quote=None):
    """dates_quote：本轮已保存的出行日期所依据的原话；安排卡说的日期出自同一段原话时沿用已存日期。"""
    if not arrange_eligible(session, trip):
        return None
    card = {"kind": "arrange_card", "inputs": {}, "heard": []}
    request = request or ArrangeRequest()
    quote = request.quote if quoted(request.quote, message) else ""
    now = local_time(now)
    document = current_document(session, trip)
    explicit = time_inputs(request, quote, message)
    fallback = quoted_window_times(day_windows, message)
    choices = [explicit]
    if fallback:
        filled = time_inputs(request, quote, message, fallback_times=fallback)
        if filled != explicit:
            choices.insert(0, filled)
    date_inputs, date_heard, date_quote = {}, [], None
    if explicit[0].get("departure") != "now":
        day, date_quote = grounded_date(request, message, document["dates"]["value"], now.date())
        if day:
            date_inputs = {"date": day, "departure": "specified"}
            saved = document["dates"]["value"]
            if saved and saved["start_date"] != saved["end_date"] and saved["start_date"] <= day <= saved["end_date"]:
                # 已填的多天行程里的某一天：说的时间只管那一天。
                date_inputs["time_date"] = day
            date_heard = [f"{int(day[5:7])}月{int(day[8:])}日"]
        elif date_quote and dates_quote and (saved := document["dates"]["value"]) and quoted(date_quote, message) and (
                quoted(date_quote, dates_quote) or quoted(dates_quote, date_quote)) and (
                saved["start_date"] == saved["end_date"] or any(word in date_quote for word in SPAN_WORDS)):
            # 对话理解总纲 §7.2 第 4 条：这句话本轮已存成出行日期（如“12.29到12.30”两天），卡上沿用，不再说没对上。
            date_inputs = {"date": saved["start_date"], "return_date": saved["end_date"], "departure": "specified"}
            date_heard = [saved_dates_heard(saved)]
        elif date_quote is not None:
            card["date_unconfirmed"] = date_quote
    for inputs, heard in [*choices, ({}, [])]:
        values, labels = date_inputs | inputs, date_heard + heard
        if not values:
            break
        try:
            merged = Preview(base_inputs=values).merged()
            Conditions(session, trip, document).prepare(merged, now)
        except (ValidationError, RequirementError):
            continue
        return {**card, "inputs": values, "heard": labels}
    if date_inputs:
        card["date_unconfirmed"] = date_quote
    return card
