from datetime import timedelta
from hashlib import sha256
import json

from sqlalchemy import func, select

from bianliang.arrange.inputs import Conditions, Inputs
from bianliang.arrange.models import ArrangeReceipt
from bianliang.arrange.recommendations import Recommendations
from bianliang.planning.facts import load_facts
from bianliang.planning.meals import effective_meals
from bianliang.planning.prepare import value
from bianliang.requirements.defaults import DEFAULT_VALUES
from bianliang.requirements.fields import Endpoint
from bianliang.requirements.service import current_document, missing_fields, unlocated_endpoints
from bianliang.workspace.lodging import choices, commitments, columns
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import _active_items, needs_interest_confirmation


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()[:32]


def version(session, trip):
    receipts = session.scalar(select(func.count()).select_from(ArrangeReceipt).where(ArrangeReceipt.trip_id == trip.trip_id))
    return digest([trip.trip_id, trip.requirement_revision, trip.basket_revision, trip.current_interest_snapshot_id,
                   trip.lodging_revision, trip.expense_revision, trip.coverage_revision, trip.current_itinerary_version_id,
                   trip.lifecycle, trip.progress_version, receipts])


def interests(session, trip, snapshot):
    previous = {row["item_id"]: row for row in snapshot.entries} if snapshot else {}
    basket, differences = [], []
    for item, catalog in _active_items(session, trip.trip_id):
        row = {"item_id": item.item_id, "title": catalog.title, "group": item.interest_group, "priority": item.priority,
               "rank": item.rank, "source": item.source, "expression": item.expression, "note": item.note}
        basket.append(row)
        before = previous.pop(item.item_id, None)
        if not before or any(row[name] != before.get(name) for name in ("priority", "rank", "expression")):
            differences.append({"action": "update" if before else "add", "before": before, "after": row})
    differences.extend({"action": "remove", "before": before, "after": None} for before in previous.values())
    return basket, differences


class Card:
    def __init__(self, session, trip, inputs: Inputs, now, starters, routes):
        document = current_document(session, trip)
        unlocated = unlocated_endpoints(document)
        # A place named in chat but not picked on the map cannot anchor the route: the card plans without it and waits
        # for a picked point, or an explicit "first_stop" / "same" that takes the default like an unset point does.
        waiting = [name for name in unlocated if getattr(inputs, name) is None]
        for name in ("start_point", "end_point"):
            if name in unlocated or isinstance(getattr(inputs, name), str):
                document[name] = {"state": "unset", "value": None, "strength": None}
        missing = missing_fields(document)
        snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
        basket, pending = interests(session, trip, snapshot)
        confirmed = bool(snapshot and snapshot.participating_groups and not needs_interest_confirmation(trip, snapshot))
        direct = confirmed and not missing
        cond = self.conditions = Conditions(session, trip, document)
        cond.prepare(inputs, now, ready=direct)
        known = {name: {**field, "source_label": "你之前填的"} for name, field in document.items() if field["state"] != "unset"}
        lodgings = [{"date": str(row.night_date), "place": row.place, "booked": row.booked,
                     "label": "已预订" if row.booked else "未预订"} for row in choices(session, trip.trip_id)]
        bookings = [columns(row) for row in commitments(session, trip.trip_id)]
        offer, rejected = None, {}
        self.recommendations = None
        start_label = "你之前填的" if value(document, "start_point") else None
        if isinstance(inputs.start_point, Endpoint):
            start_label = "你选的起点"
        if not direct and cond.valid_window:
            excluded = {row["item_id"] for row in basket if row["priority"] == "backup"}
            excluded.update(diff["before"]["item_id"] for diff in pending if diff["action"] == "remove")
            daily = dict(cond.document)
            for night in lodgings:
                if night["date"] == str(cond.day - timedelta(days=1)):
                    daily["start_point"] = {"state": "value", "value": night["place"]}
                if night["date"] == str(cond.day):
                    daily["end_point"] = {"state": "value", "value": night["place"]}
            self.recommendations = Recommendations(starters, daily, cond.day, load_facts(session), routes(cond.window["start"]), excluded, bookings)
            offer, rejected = self.recommendations.choose(inputs)
            if not value(cond.document, "start_point") and "start_point" not in waiting:
                point = offer["first_point"] if offer else self.basket_endpoint(basket)
                if point:
                    cond.set("start_point", point)
                    start_label = "请自行到达第一站"
            if (not value(cond.document, "end_point") and "end_point" not in waiting
                    and (point := value(cond.document, "start_point"))):
                cond.set("end_point", point)
        added = [row for row in offer["items"] if row["item_id"] not in {item["item_id"] for item in basket}] if offer else []
        suggestions = {raw["field"]: {key: raw[key] for key in ("state", "value", "strength")} for raw in cond.changes}
        unresolved = missing_fields(cond.document)
        pending_suggestions = suggestions.copy()
        if "meal_authorizations" in unresolved:
            dates = value(cond.document, "dates")
            meals = value(cond.document, "meal_authorizations")
            retained = {key: [row for row in entries if dates["start_date"] <= row["date"] <= dates["end_date"]]
                        for key, entries in meals.items()}
            pending_suggestions["meal_authorizations"] = {"state": "value", "value": retained, "strength": None}
            cond.notes.append("出游日期有变，请核对新日期内的用餐安排。")
        fields = list(dict.fromkeys([*missing, *pending_suggestions, *unresolved]))
        party = value(cond.document, "party")
        if document["budget"]["state"] == "unset" and cond.document["budget"]["state"] == "unlimited":
            cond.notes.append("暂不设硬预算，显示费用估算。")
        if not any(meal["meal"] in ("lunch", "dinner") for meal in effective_meals(cond.document, cond.day, cond.window)):
            cond.notes.append("这段时间不安排正餐。")
        if party and not party.get("breakdown"):
            cond.notes.append(f"按 {party['size']} 人、成人票估算。")
        state = "ready" if direct and not cond.changes else "needs_input"
        actions = []
        if not direct and not offer and inputs.skip_sets and not inputs.set_id:
            cond.notes.append("这个时段能排下的组合都看过了，可以从头再看，或换日期、延长时间。")
        elif not direct and not offer:
            cond.notes.append("这个时段没有能核对完整往返的组合，可以换日期、延长时间，或进入自己细选。")
            actions.append({"date": str(cond.day + timedelta(days=1)), "departure": "specified"})
            if cond.window["end"] < "23:00":
                actions.append({"end": "23:00"})
        echoes = inputs.model_dump(mode="json", exclude_unset=True, exclude_none=True)
        if not direct and cond.valid_window:
            echoes.update(date=str(cond.day), start=cond.window["start"], end=cond.window["end"])
            if inputs.departure == "now":
                echoes["departure"] = "specified"
        adopted = {"add_items": added, "confirm_changes": pending, "conditions": suggestions}
        fingerprint = digest([state, str(cond.day), cond.window, adopted, offer and
                              [offer["set_id"], [row["item_id"] for row in offer["items"]]], unresolved])
        end_label = None if isinstance(inputs.end_point, Endpoint) or value(document, "end_point") or "end_point" in waiting else "回到起点"
        self.view = {"card_id": f"{now:%Y%m%d%H%M%S}.{version(session, trip)}.{fingerprint}", "state": state,
                     "inputs": echoes, "known": known, "date": str(cond.day), "window": cond.window,
                     "start_point": value(cond.document, "start_point"), "start_label": start_label,
                     "end_point": value(cond.document, "end_point"), "end_label": end_label,
                     "pending_fields": [{"field": name, "suggestion": pending_suggestions.get(name)} for name in fields],
                     "options": {"departure": ["now", "specified"], "duration": ["2h", "half_day", "custom"],
                                 "party_size": [1, 2, 3, "more"], "party_range": [1, 20]},
                     "defaults": DEFAULT_VALUES, "lodging": lodgings, "commitments": bookings,
                     "basket": basket, "pending_changes": pending, "recommendation": offer, "rejected_sets": rejected,
                     "adoption_preview": adopted, "notes": cond.notes, "suggested_edits": actions,
                     "can_submit": cond.valid_window and not unresolved and bool(added or any(row["priority"] != "backup" for row in basket))}

    def basket_endpoint(self, basket):
        rows = self.recommendations.checker.rows
        for item in basket:
            if item["priority"] == "backup":
                continue
            catalog = rows["catalog"][item["item_id"]]
            place = rows["place"].get(catalog.get("place_id"))
            if place:
                return {"place_id": place["place_id"], "label": place["name"], "coordinate_system": place["coordinate_system"],
                        "lat": place["latitude"], "lon": place["longitude"], "source": "catalog"}
