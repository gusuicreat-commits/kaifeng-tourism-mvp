from copy import deepcopy

from fastapi import HTTPException

from bianliang.content.models import CatalogItem
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import adopt_interest_differences


def merged_timing(existing, new_timing):
    timing = {**existing, **new_timing}
    if "start" in new_timing and "end" not in new_timing:
        timing.pop("end", None)
    if "date" in new_timing:
        timing.pop("trip_day", None)
    elif "trip_day" in new_timing:
        timing.pop("date", None)
    return timing


def interest_difference(session, payload, channel):
    diff = deepcopy(payload["change"])
    item = session.get(CatalogItem, diff["item_id"], populate_existing=True)
    if diff["action"] != "remove" and (item is None or item.publish_status != "published"):
        raise HTTPException(409, "catalog_item_unavailable")
    existing = (payload.get("from") or {}).get("expression", {})
    new_timing = diff.pop("timing", {})
    timing_quote = diff.pop("timing_quote", None)
    quote_turn = diff.pop("quote_turn", None)
    timing = merged_timing(existing.get("timing", {}), new_timing)
    expression = {**existing, "channel": channel, "quote": diff.pop("quote")}
    if timing:
        expression["timing"] = timing
        if quote := timing_quote or existing.get("timing_quote"):
            expression["timing_quote"] = quote
        if quote_turn:
            expression["quote_turn"] = quote_turn
        elif new_timing:
            expression.pop("quote_turn", None)
    return {**diff, "expression": expression}


def apply_interest_changes(session, trip, owner, payloads, *, channel, requirements_before=None,
                           now=None, defer_adjustment=False):
    from bianliang.planning.input_adjustments import queue_adjustment

    previous = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if payloads and trip.current_interest_snapshot_id else None
    differences = [interest_difference(session, payload, channel) for payload in payloads]
    snapshot = adopt_interest_differences(session, trip, owner, differences, defer_adjustment=True) if differences else None
    adjustment = None if defer_adjustment else queue_adjustment(
        session, trip, requirements_before=requirements_before, interests_before=previous, now=now)
    return snapshot, adjustment
