from copy import deepcopy
from datetime import date

from bianliang.requirements.defaults import effective_value
from bianliang.time_words import FREE_PERIODS

DOCUMENT_KEY = "_free_periods"
PERIOD_NAMES = {FREE_PERIODS[period]: period for period in ("上午", "下午", "晚上")}


def period_entry(day, window, edges, provenance):
    calendar_day = date.fromisoformat(day)
    periods = "、".join(PERIOD_NAMES[edge, window[edge]] for edge in sorted(edges, reverse=True))
    return {"label": f"{calendar_day.month}月{calendar_day.day}日{periods}", "window": window, "provenance": provenance}


def pending_views(pending):
    return [{"date": day, "label": entry["label"], "window": entry["window"]} for day, entry in sorted(pending.items())]


def resolve(document, pending, overridden_days=()):
    dates = document["dates"]["value"]
    windows = deepcopy(effective_value(document, "day_windows"))
    adopted, notices = [], []
    for day, entry in sorted(pending.items()):
        label = entry["label"]
        if not dates["start_date"] <= day <= dates["end_date"]:
            notices.append(f"你之前说的 {label}自己安排不在这次的日期里，没有采用。")
        elif day not in overridden_days:
            windows["overrides"][day] = entry["window"]
            adopted.append(entry)
            notices.append(f"按你之前说的，{label}不安排。")
    return windows, adopted, notices
