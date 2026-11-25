from calendar import isleap
from datetime import date
from itertools import pairwise

from bianliang.content.opening import local_datetime, regular_matches, regular_views


def validity(row):
    start = date.fromisoformat(row["valid_from"])
    end = date.fromisoformat(row["valid_to"]) if row.get("valid_to") else date.max
    if lower := local_datetime(row.get("effective_from")):
        start = max(start, lower.date())
    if upper := local_datetime(row.get("effective_to")):
        end = min(end, upper.date())
    return start.toordinal(), end.toordinal() + 1


def calendar_days(start, stop, seasonal):
    """Within fixed validity bounds, weekdays repeat weekly or by Gregorian year shape."""
    if not seasonal:
        yield from map(date.fromordinal, range(start, min(start + 7, stop)))
        return
    first, last = date.fromordinal(start).year, date.fromordinal(stop - 1).year
    full_calendars = set()
    for year in range(first, last + 1):
        january = date(year, 1, 1)
        if first < year < last:
            shape = january.weekday(), isleap(year)
            if shape in full_calendars:
                continue
            full_calendars.add(shape)
        yield from map(date.fromordinal, range(max(start, january.toordinal()),
                                              min(stop, date(year, 12, 31).toordinal() + 1)))


def segment_overlap(rows):
    bounds = [(row, *validity(row)) for row in rows]
    boundaries = sorted({point for _, start, stop in bounds for point in (start, stop)})
    checked = set()
    for start, stop in pairwise(boundaries):
        active = [row for row, lower, upper in bounds if lower <= start < upper]
        if len({row["segment"] for row in active}) < 2:
            continue
        for day in calendar_days(start, stop, any(row.get("season_start_md") for row in active)):
            matching = [row for row in active if regular_matches(row, day)]
            identities = tuple(row["regular_rule_id"] for row in matching)
            if identities in checked:
                continue
            checked.add(identities)
            windows = [view for view in regular_views(matching, date(2000, 1, 1))
                       if view["opens_at"] and view["closes_at"]]
            for left, right in pairwise(windows):
                if right["opens_at"] < left["closes_at"]:
                    return {"business_date": day.isoformat(), "segments": [left["segment"], right["segment"]],
                            "rule_ids": left["rule_ids"] + right["rule_ids"]}
    return None
