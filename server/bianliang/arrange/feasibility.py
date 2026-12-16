from copy import deepcopy
from dataclasses import dataclass
from datetime import date

from bianliang.planner.contract import Location
from bianliang.planner.park_time import per_move_minutes
from bianliang.planner.traffic import peak_extra
from bianliang.planning.facts import usable
from bianliang.planning.meals import clock_minute
from bianliang.planning.opening_checks import day_issue
from bianliang.planning.prepare import Preparation, value
from bianliang.planning.transfers import Gap, peak_extra_minutes, transfer_modes
from bianliang.requirements.defaults import daily_window, effective_value
from bianliang.workspace.service import ITEM_GROUPS

TRANSFER_MARGIN = 10


@dataclass(frozen=True)
class Fit:
    first: Location
    finish_minute: int


def as_endpoint(location):
    return {"place_id": location.place_id, "label": location.label, "lat": location.lat, "lon": location.lon,
            "coordinate_system": location.coordinate_system, "source": "catalog"}


class Feasibility:
    def __init__(self, rows, document, day: date, provider, bookings):
        self.rows, self.document, self.day, self.provider = rows, deepcopy(document), day, provider
        self.window = daily_window(document, day)
        self.start, self.end = (clock_minute(self.window[key]) for key in ("start", "end"))
        self.modes = effective_value(document, "transport_modes")
        self.legs = {}
        self.bookings = {row["item_id"]: row for row in bookings if row["kind"] in ("booked_session", "booked_activity")}

    def travel(self, origin, destination, departure):
        if origin is None or destination is None:
            return 0
        if origin.loc_id == destination.loc_id:
            return TRANSFER_MARGIN
        key = (origin.loc_id, destination.loc_id)
        if key not in self.legs:
            modes = transfer_modes(origin, destination, self.modes)
            result = self.provider.estimate(origin, destination, modes, self.day)
            if isinstance(result, Gap) and len(modes) < len(self.modes):
                result = self.provider.estimate(origin, destination, [mode for mode in self.modes if mode not in modes], self.day)
            self.legs[key] = result
        estimate = self.legs[key]
        if isinstance(estimate, Gap):
            return None
        maximum = peak_extra_minutes(estimate.mode, estimate.minutes, estimate.source_ref)
        return estimate.minutes + peak_extra(maximum, departure) + TRANSFER_MARGIN

    def park_departures(self, prep, park, options, index, entered, failures):
        gate = prep.locations[park.loc_id]

        def walk(position, previous, minute, occupied, latest_entry):
            if position == len(options) or not any(row.parent_activity_id for row in options[position]):
                exit_minutes = 0
                if park.park_duration_fixed:
                    entry = max(entered, minute + exit_minutes - park.duration_min)
                    if entry > latest_entry or occupied + exit_minutes > park.duration_min:
                        failures.add("no_session")
                        return
                    finish = entry + park.duration_min
                else:
                    minimum = (park.park_base_min or park.duration_min) + occupied + exit_minutes
                    finish = max(minute + exit_minutes, entered + minimum)
                yield position, finish
                return
            for child in options[position]:
                if child.parent_activity_id != park.activity_id:
                    continue
                location = prep.locations[child.loc_id]
                # 园内移动与主引擎一致：不查路线，进园后第一项、最后一项到出园不加时间，项目之间按每次换场时间。
                leg = 0 if previous.loc_id == gate.loc_id else per_move_minutes()
                arrive = minute + leg
                starts = child.fixed_start if child.fixed_start is not None else max(arrive, child.earliest_start)
                ends = starts + child.duration_min
                if arrive > starts or ends > child.latest_end or (child.last_entry is not None and starts > child.last_entry):
                    failures.add("no_session" if child.fixed_start is not None else "closed")
                    continue
                last_admission = min(latest_entry, starts - (occupied + leg))
                if child.admission_deadline is not None:
                    last_admission = min(last_admission, child.admission_deadline)
                if entered > last_admission:
                    failures.add("no_session")
                    continue
                yield from walk(position + 1, location, ends, occupied + leg + child.duration_min, last_admission)

        yield from walk(index, gate, entered, 0, park.last_entry if park.last_entry is not None else park.latest_end)

    def check(self, items):
        entries = [{"item_id": item.item_id, "interest_group": item.group, "priority": "must"} for item in items]
        prep = Preparation("arrange", entries, self.document, [], self.day, self.rows, self.provider)
        assigned = value(self.document, "day_assignments", {})
        for entry in entries:
            identity = entry["item_id"]
            catalog = prep.facts.get("catalog", identity)
            if not usable(catalog) or ITEM_GROUPS[catalog["item_type"]] != entry["interest_group"]:
                return None, "missing_facts"
            if assigned.get(identity, str(self.day)) != str(self.day):
                return None, "unavailable_date"
            booking = self.bookings.get(identity)
            if booking and str(booking["date"]) != str(self.day):
                return None, "unavailable_date"
            issue = day_issue(prep.facts, catalog, self.day, self.window, booking)
            if issue:
                if issue["reason"] in ("outside_hours", "closed"):
                    return None, "closed"
                return None, "no_session" if catalog["item_type"] == "program" else "missing_facts"
            if catalog["item_type"] == "place":
                prep.place(entry, catalog)
        prep.nest_place_projects()
        for entry in entries:
            catalog = prep.facts.get("catalog", entry["item_id"])
            if catalog["item_type"] == "program":
                prep.program(entry, catalog)
            elif catalog["item_type"] in ("vendor", "food"):
                prep.eat(entry, catalog)
        prep.set_park_project_durations()
        options = []
        for item in items:
            booking = self.bookings.get(item.item_id)
            session_id = booking["session_id"] if booking and booking["kind"] == "booked_session" else None
            options.append([activity for activity in prep.activities if activity.item_id == item.item_id and
                            (session_id is None or prep.details[activity.activity_id].get("session_id") == session_id)])
        for item, candidates in zip(items, options):
            if not candidates:
                return None, "no_session" if self.rows["catalog"][item.item_id]["item_type"] == "program" else "missing_facts"
        start = prep.endpoint("start_point") if value(self.document, "start_point") else None
        end = prep.endpoint("end_point") if value(self.document, "end_point") else None
        if (not start and value(self.document, "start_point")) or (not end and value(self.document, "end_point")):
            return None, "missing_facts"
        failures = set()

        def visit(index, minute, previous, first):
            if index == len(options):
                leg = self.travel(previous, end, minute)
                if leg is not None and minute + leg <= self.end:
                    return Fit(first, minute + leg)
                failures.add("missing_route" if leg is None else "too_long")
                return None
            for activity in options[index]:
                if activity.parent_activity_id:
                    continue
                location = prep.locations[activity.loc_id]
                leg = self.travel(previous or start, location, minute)
                if leg is None:
                    failures.add("missing_route")
                    continue
                arrival = minute + leg
                begins = max(arrival, activity.earliest_start)
                if activity.fixed_start is not None:
                    if arrival > activity.fixed_start or (activity.admission_deadline is not None and arrival > activity.admission_deadline):
                        failures.add("no_session")
                        continue
                if activity.last_entry is not None and begins > activity.last_entry:
                    failures.add("closed")
                    continue
                departures = [(index + 1, begins + activity.duration_min)]
                if index + 1 < len(options) and any(row.parent_activity_id for row in options[index + 1]):
                    departures = self.park_departures(prep, activity, options, index + 1, begins, failures)
                for next_index, finish in departures:
                    if finish > activity.latest_end or finish > self.end:
                        failures.add("no_session" if activity.fixed_start is not None else
                                     "closed" if finish > activity.latest_end else "too_long")
                        continue
                    fit = visit(next_index, finish, location, first or location)
                    if fit:
                        return fit
            return None

        fit = visit(0, self.start, None, None)
        reason = next((code for code in ("missing_route", "no_session", "too_long", "closed") if code in failures), "missing_facts")
        return fit, None if fit else reason
