import re
from datetime import timedelta
from unicodedata import normalize

from pydantic import ValidationError
from sqlalchemy import select

from bianliang.arrange.inputs import Conditions, Preview
from bianliang.assistant.contract import ArrangeRequest
from bianliang.requirements.errors import RequirementError
from bianliang.requirements.service import current_document
from bianliang.time_words import ARRANGE_DEFAULTS, ARRANGE_PERIOD_EVIDENCE, DURATION_LABELS, DURATION_MINUTES, number
from bianliang.workflow.budget import quoted
from bianliang.workflow.gaps import BEFORE_DEPARTURE
from bianliang.workflow.interest_timing import DATE_REF, date_references
from bianliang.workflow.replanning import local_time
from bianliang.workflow.time_quotes import clock_grounded, quoted_durations, spoken_clocks
from bianliang.workspace.models import BasketItem


def grounded_date(request, quote, span, today):
    quote = normalize("NFKC", "".join(quote.split()))
    upcoming = {"start_date": str(today), "end_date": str(today + timedelta(days=366))}
    absolute = str(request.date) if request.date else None
    for match in DATE_REF.finditer(quote):
        token = match[0]
        if match["relative"]:
            day = next(iter(date_references(token, upcoming, today)))
            if {"today": "今天", "tomorrow": "明天"}.get(request.day_ref) == token or absolute == day:
                return day
        elif match["ordinal"]:
            if request.day_ref == f"day:{number(match['ordinal'])}":
                if dates := date_references(token, span, today):
                    return next(iter(dates))
        elif absolute:
            if match["iso"] == absolute:
                return absolute
            if match["day"]:
                year = re.search(r"(\d{4})年$", quote[:match.start()])
                if year:
                    if int(year[1]) != request.date.year:
                        continue
                    dates = date_references(token, {"start_date": absolute, "end_date": absolute}, today)
                else:
                    dates = date_references(token, span, today) or date_references(token, upcoming, today)
                if absolute == next(iter(dates), None):
                    return absolute
    return None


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
    period_text = DATE_REF.sub("", quote)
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


def arrange_card_if_eligible(session, trip, request, message, *, now, day_windows=()):
    if not arrange_eligible(session, trip):
        return None
    card = {"kind": "arrange_card", "inputs": {}, "heard": []}
    request = request or ArrangeRequest()
    quote = request.quote if quoted(request.quote, message) else ""
    if not quote and not day_windows:
        return card
    now = local_time(now)
    document = current_document(session, trip)
    explicit = time_inputs(request, quote, message)
    fallback = quoted_window_times(day_windows, message)
    choices = [explicit]
    if fallback:
        filled = time_inputs(request, quote, message, fallback_times=fallback)
        if filled != explicit:
            choices.insert(0, filled)
    date_inputs, date_heard = {}, []
    if explicit[0].get("departure") != "now":
        day = grounded_date(request, quote, document["dates"]["value"], now.date())
        if day:
            date_inputs = {"date": day, "departure": "specified"}
            date_heard = [f"{int(day[5:7])}月{int(day[8:])}日"]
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
    return card
