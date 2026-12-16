from datetime import date

from bianliang.planner.policy import POLICY, STAGED_POLICY_VERSIONS
from bianliang.planner.traffic import peak_extra
from bianliang.planning.availability import opening_window
from bianliang.planning.facts import Facts
from bianliang.planning.multiday import planner_timing, trip_dates
from bianliang.planning.prepare import in_session_window, value

DAY_LABELS = ("第一天", "第二天", "第三天")


def clock_text(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def opening_reason(snapshot, options, day, start, last, title, period):
    details = snapshot["activity_details"]
    if any(option.get("fixed_start") is not None for option in options):
        return None
    places = {details[option["activity_id"]].get("place_id") for option in options}
    if len(places) != 1 or None in places:
        return None
    facts = Facts(snapshot["available_facts"])
    target = date.fromisoformat(day)
    hours = []
    for rule in facts.opening(next(iter(places)), target):
        if rule["closed"]:
            continue
        window = opening_window(facts, rule, target)
        if window is None or (window[0] <= last and start < window[1]):
            return None
        closes_at = rule["closes_at"]
        next_day = "次日 " if closes_at.date() > target else ""
        hours.append(f"{rule['opens_at']:%H:%M}–{next_day}{closes_at:%H:%M}")
    return f"{title}{period}不营业（营业 {'、'.join(hours)}）" if hours else None


def earliest_visit_end(option, activities, day, start, last):
    parent = activities.get(option.get("parent_activity_id"))
    earliest = max(start, option["earliest_start"], day["window_start"])
    if parent:
        parent_start = max(parent["earliest_start"], day["window_start"])
        entry = 0 if parent["park_duration_fixed"] else parent["park_base_min"] or POLICY.entry_overhead_min
        earliest = max(earliest, parent_start + entry)
    if option["fixed_start"] is not None:
        if option["fixed_start"] < earliest:
            return None
        earliest = option["fixed_start"]
    if option["last_entry"] is not None:
        last = min(last, option["last_entry"])
    finish = earliest + option["duration_min"]
    if earliest > last or finish > option["latest_end"]:
        return None
    if parent:
        deadlines = [value for value in (parent["last_entry"], option["admission_deadline"]) if value is not None]
        if deadlines and parent_start > min(deadlines):
            return None
        finish = max(finish, parent_start + parent["duration_min"])
        if finish > parent["latest_end"]:
            return None
    elif option["park_empty_min"] is not None:
        finish = max(finish, earliest + option["park_empty_min"])
        if finish > option["latest_end"]:
            return None
    return finish, (parent or option)["loc_id"]


def return_bound(snapshot, day, options, activities, start, last):
    transfers = {(row.get("date") or snapshot["date"], row["from_loc"], row["to_loc"]): row
                 for row in snapshot["transfers"]}
    destination = day["end"]["loc_id"]
    arrivals = []
    for option in options:
        visit = earliest_visit_end(option, activities, day, start, last)
        if visit is None:
            continue
        finish, origin = visit
        if origin == destination:
            arrivals.append(finish)
            continue
        leg = transfers.get((day["date"], origin, destination))
        if leg is None:
            return None
        arrivals.append(finish + leg["minutes"] + peak_extra(leg.get("peak_extra_min", 0), finish))
    return min(arrivals, default=None)


def day_reason(snapshot, day, day_label, timing, period, identity, title):
    last = timing.end - 1 if timing.end is not None else timing.start
    activities = {option["activity_id"]: option for option in snapshot["activities"]
                  if (option.get("date") or snapshot["date"]) == day["date"]}
    options = [option for option in activities.values() if identity in option["satisfies_items"]]
    if options and (reason := opening_reason(snapshot, options, day["date"], timing.start, last, title, period)):
        return reason
    if day["window_start"] > last:
        return f"{day_label}行程 {clock_text(day['window_start'])} 出发，赶不上{period}时段"
    finish = return_bound(snapshot, day, options, activities, timing.start, last)
    end = day["window_end"]
    if (finish is None or finish <= end) and timing.start < end:
        return None
    reason = f"{day_label}行程 {clock_text(end)} 结束，{period}时段放不下"
    if finish is not None and end < finish <= 1440:
        reason += f"。可以把当天结束时间延后到 {clock_text((finish + 14) // 15 * 15)} 左右再试"
    return reason


def time_reason(snapshot, timing, labels, identity, title):
    if timing.start is None:
        return None
    target = str(timing.date) if timing.date else None
    period = labels.get("time_label") or labels["start"]
    day_labels = {str(day): label for day, label in zip(trip_dates(snapshot["document"]), DAY_LABELS)}
    reasons = [day_reason(snapshot, day, day_labels.get(day["date"], "当天"), timing, period, identity, title)
               for day in snapshot["days"] if day and (target is None or day["date"] == target)]
    if reasons and all(reasons):
        return "。".join(dict.fromkeys(reasons))
    return None


def timing_tradeoffs(snapshot, days):
    notices = []
    independent = (snapshot.get("planner_input") or {}).get("policy_version") in STAGED_POLICY_VERSIONS
    for entry in snapshot["entries"]:
        timing = planner_timing(entry, snapshot["document"])
        if not timing or entry["priority"] == "backup":
            continue
        identity = entry["item_id"]
        rows = [row for day in days for row in day["activities"] if identity in row["satisfies_items"]]
        on_date = [row for row in rows if timing.date is None or row["date"] == str(timing.date)]
        labels = entry["expression"]["timing"]
        missed = []
        if timing.date and not on_date:
            missed.append(labels.get("date_label") or str(timing.date))
        time_missed = timing.start is not None and not any(
            timing.start <= row["start"] < (timing.end or timing.start + 1) for row in (rows if independent else on_date)
        )
        if time_missed:
            missed.append(labels.get("time_label") or labels["start"])
        if missed:
            title = entry.get("title", identity)
            reason = time_reason(snapshot, timing, labels, identity, title) if time_missed else None
            if not reason:
                reason = ("期望日期或时段未能与本次其他安排同时满足" if rows and not time_missed else
                          "期望时段未能与本次条件及其他安排同时满足" if rows else "此项未排入本次方案")
            notices.append({"item_id": identity, "reason": "timing_preference_unmet", "date": rows[0]["date"] if rows else None,
                            "text": f"{title}未能排在{' · '.join(missed)}。{reason}。"})
    return notices


def session_tradeoffs(snapshot, days):
    document = snapshot["document"]
    if document.get("session_preferences", {}).get("strength") != "soft":
        return []
    preferences = value(document, "session_preferences", {})
    notices = []
    for entry in snapshot["entries"]:
        identity = entry["item_id"]
        preference = preferences.get(identity)
        if not preference or entry["priority"] == "backup":
            continue
        selected = [row for day in days for row in day["activities"]
                    if row["kind"] == "session" and identity in row["satisfies_items"]]
        target, window = preference["date"], preference["window"]
        if any(target in (None, row["date"]) and in_session_window(preference, row["start"]) for row in selected):
            continue
        requested = f"{target} {window['start']}–{window['end']}" if target else f"{window['start']}–{window['end']}"
        title = entry.get("title") or identity
        actual = f"本次安排在 {clock_text(selected[0]['start'])}。" if selected else "本次未安排该节目。"
        notices.append({"item_id": identity, "reason": "session_preference_unmet", "date": selected[0]["date"] if selected else None,
                        "text": f"{title}未排在偏好的场次时段（{requested}）。{actual}"})
    return notices
