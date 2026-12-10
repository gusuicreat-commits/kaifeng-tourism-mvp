from datetime import date, timedelta
from hashlib import sha256
import json

from sqlalchemy import func, select

from bianliang.arrange.inputs import Conditions, Inputs, Pick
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


def date_of(text):
    return date.fromisoformat(text)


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
        facts = load_facts(session)
        lodgings = [{"date": str(row.night_date), "place": row.place, "booked": row.booked,
                     "label": "已预订" if row.booked else "未预订"} for row in choices(session, trip.trip_id)]
        bookings = [columns(row) for row in commitments(session, trip.trip_id)]
        self.recommenders, days = {}, []
        start_label = "你之前填的" if value(document, "start_point") else None
        if isinstance(inputs.start_point, Endpoint):
            start_label = "你选的起点"
        first, last = cond.days[0], cond.days[-1]
        # 只用新日期范围里还要过夜的那几晚（缩短行程后，最后一天及以后的住处不再算）。
        nights = {night["date"]: night["place"] for night in lodgings if str(first) <= night["date"] < str(last)}
        unset = {"state": "unset", "value": None, "strength": None}
        trip_start = value(cond.document, "start_point")
        free_days = set(value(cond.document, "free_days") or [])
        for day in cond.days:
            offer, rejected = None, {}
            if str(day) in free_days:
                # 留作自由活动的那天不推荐地点，免得采纳后变成那天必去。
                days.append({"date": str(day), "window": cond.windows[day], "recommendation": None, "rejected_sets": {},
                             "note": "这天留作自由活动，不推荐地点。"})
                continue
            if not direct and cond.valid_window:
                excluded = {row["item_id"] for row in basket if row["priority"] == "backup"}
                excluded.update(diff["before"]["item_id"] for diff in pending if diff["action"] == "remove")
                # 前几天推荐过的地点不再推荐。
                excluded.update(item["item_id"] for row in days if row["recommendation"] for item in row["recommendation"]["items"])
                daily = dict(cond.document)
                # 多天时，中间几天从前一晚的住处出发、回到当晚的住处；还没定住处时按当天第一站往返核对。
                if str(day - timedelta(days=1)) in nights:
                    daily["start_point"] = {"state": "value", "value": nights[str(day - timedelta(days=1))]}
                elif day != first:
                    daily["start_point"] = unset
                if str(day) in nights:
                    daily["end_point"] = {"state": "value", "value": nights[str(day)]}
                elif day != last:
                    daily["end_point"] = unset
                elif day != first and not value(cond.document, "end_point") and "end_point" not in waiting and trip_start:
                    # 最后一天回到整趟行程的起点（“回到起点”）。
                    daily["end_point"] = {"state": "value", "value": trip_start}
                recommender = Recommendations(starters, daily, day, facts, routes(cond.windows[day]["start"]), excluded, bookings)
                offer, rejected = recommender.choose(inputs, inputs.picks.get(day, Pick()))
                self.recommenders[day] = recommender
                if day == first and not trip_start and "start_point" not in waiting:
                    trip_start = offer["first_point"] if offer else self.basket_endpoint(basket, recommender)
            days.append({"date": str(day), "window": cond.windows[day], "recommendation": offer, "rejected_sets": rejected,
                         "note": None})
        if self.recommenders:
            if not value(cond.document, "start_point") and "start_point" not in waiting and trip_start:
                cond.set("start_point", trip_start)
                start_label = "请自行到达第一站"
            if (not value(cond.document, "end_point") and "end_point" not in waiting
                    and (point := value(cond.document, "start_point"))):
                cond.set("end_point", point)
        offers = {row["date"]: row["recommendation"] for row in days if row["recommendation"]}
        # 换一个时也不能换成别的天推荐了的地点。
        for day, recommender in self.recommenders.items():
            recommender.excluded |= {item["item_id"] for key, offer in offers.items() if key != str(day) for item in offer["items"]}
        basket_ids = {item["item_id"] for item in basket}
        added = [row for offer in offers.values() for row in offer["items"] if row["item_id"] not in basket_ids]
        if len(cond.days) > 1 and added:
            # 多天时每一组是按那天的时间核对的，采纳后固定在那天。
            dates = value(cond.document, "dates")
            assigned = {**{item: key for item, key in (value(cond.document, "day_assignments") or {}).items()
                           if dates["start_date"] <= key <= dates["end_date"]},
                        **{row["item_id"]: key for key, offer in offers.items() for row in offer["items"] if row["item_id"] not in basket_ids}}
            cond.set("day_assignments", assigned)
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
        if not any(meal["meal"] in ("lunch", "dinner") for day in cond.days
                   for meal in effective_meals(cond.document, day, cond.windows[day])):
            cond.notes.append("这段时间不安排正餐。")
        if party and not party.get("breakdown"):
            cond.notes.append(f"按 {party['size']} 人、成人票估算。")
        state = "ready" if direct and not cond.changes else "needs_input"
        echoes = inputs.model_dump(mode="json", exclude_unset=True, exclude_none=True)
        echoes.pop("picks", None)
        if not direct and cond.valid_window:
            echoes.update(date=str(first), return_date=str(last))
            if cond.time_date:
                echoes["time_date"] = str(cond.time_date)
            elif cond.time_dropped:
                for name in ("time_date", "start", "end", "duration"):
                    echoes.pop(name, None)
            if cond.departed_at:
                echoes["depart_at"] = cond.departed_at
            if inputs.departure == "now":
                echoes["departure"] = "specified"
            picks = {}
            for row in days:
                pick = inputs.picks.get(date_of(row["date"]), Pick())
                offer = row["recommendation"]
                if offer:
                    picks[row["date"]] = {"set_id": offer["set_id"], "skip_sets": pick.skip_sets,
                                          "replacements": pick.replacements if pick.set_id == offer["set_id"] else {}}
                    continue
                elif pick.skip_sets:
                    picks[row["date"]] = {"skip_sets": pick.skip_sets}
                if row["note"]:
                    continue
                row["note"] = ("这个时段能排下的组合都看过了，可以从头再看，或换日期、延长时间。" if pick.skip_sets and not pick.set_id
                               else "这段时间排不下合适的地点，可以换个日期、延长时间，或去「自己细选」。")
            if picks:
                echoes["picks"] = picks
        adopted = {"add_items": added, "confirm_changes": pending, "conditions": suggestions}
        fingerprint = digest([state, {str(day): window for day, window in cond.windows.items()}, adopted,
                              [[row["recommendation"]["set_id"], [item["item_id"] for item in row["recommendation"]["items"]]]
                               if row["recommendation"] else None for row in days], unresolved])
        end_label = None if isinstance(inputs.end_point, Endpoint) or value(document, "end_point") or "end_point" in waiting else "回到起点"
        self.view = {"card_id": f"{now:%Y%m%d%H%M%S}.{version(session, trip)}.{fingerprint}", "state": state,
                     "inputs": echoes, "known": known, "dates": {"start_date": str(first), "end_date": str(last)}, "days": days,
                     "start_point": value(cond.document, "start_point"), "start_label": start_label,
                     "end_point": value(cond.document, "end_point"), "end_label": end_label,
                     "pending_fields": [{"field": name, "suggestion": pending_suggestions.get(name)} for name in fields],
                     "options": {"departure": ["now", "specified"], "duration": ["half_day", "day", "custom"],
                                 "party_size": [1, 2, 3, "more"], "party_range": [1, 20], "max_days": 3},
                     "defaults": DEFAULT_VALUES, "lodging": lodgings, "commitments": bookings,
                     "basket": basket, "pending_changes": pending,
                     "adoption_preview": adopted, "notes": cond.notes,
                     "can_submit": cond.valid_window and not unresolved and bool(added or any(row["priority"] != "backup" for row in basket))}

    def basket_endpoint(self, basket, recommender):
        rows = recommender.checker.rows
        for item in basket:
            if item["priority"] == "backup":
                continue
            catalog = rows["catalog"][item["item_id"]]
            place = rows["place"].get(catalog.get("place_id"))
            if place:
                return {"place_id": place["place_id"], "label": place["name"], "coordinate_system": place["coordinate_system"],
                        "lat": place["latitude"], "lon": place["longitude"], "source": "catalog"}
