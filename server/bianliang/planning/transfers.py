from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from typing import Any, Protocol

from bianliang.planner.contract import Activity, Location, is_open_endpoint
from bianliang.planner.traffic import peak_extra
from bianliang.providers.coordinates import distance_m, gcj02_point

TAXI_WAIT_MIN = 5
PEAK_ROAD_PERCENT = 50


def peak_extra_minutes(mode: str, minutes: int, source_ref: dict) -> int:
    if mode not in ("taxi", "drive"):
        return 0
    road = minutes - (source_ref.get("taxi_wait_min", TAXI_WAIT_MIN) if mode == "taxi" else 0)
    return (max(0, road) * PEAK_ROAD_PERCENT + 99) // 100


def leg_key(row):
    return row.get("date"), row["from_loc"], row["to_loc"]


def with_transfer_overrides(snapshot, overrides):
    if not overrides:
        return snapshot
    chosen = {leg_key(row): row for row in overrides}

    def apply(transfers):
        return [chosen.get(leg_key(row), row) for row in transfers]

    return {**snapshot, "transfers": apply(snapshot["transfers"]), "planner_input": {
        **snapshot["planner_input"], "transfers": apply(snapshot["planner_input"]["transfers"])}}


@dataclass(frozen=True)
class Estimate:
    minutes: int
    mode: str
    source_ref: dict[str, Any]


@dataclass(frozen=True)
class Gap:
    reason: str
    source_ref: dict[str, Any] | None = None


class TransferProvider(Protocol):
    def estimate(self, origin: Location, destination: Location, modes: list[str], day: date) -> Estimate | Gap: ...


def transfer_modes(origin: Location, destination: Location, modes: list[str]) -> list[str]:
    first = gcj02_point(origin.lon, origin.lat, origin.coordinate_system)
    second = gcj02_point(destination.lon, destination.lat, destination.coordinate_system)
    if first is None or second is None:
        return modes
    meters = distance_m(first, second)
    if meters > 3000 and ("taxi" in modes or "drive" in modes):
        return [mode for mode in modes if mode != "walk"] or modes
    if meters < 1000 and "walk" in modes:
        return [mode for mode in modes if mode != "transit"] or modes
    return modes


def transfer_pairs(activities: list[Activity], start: Location | None, end: Location | None) -> list[tuple[str, str]]:
    start_id = start.loc_id if start else None
    end_id = end.loc_id if end else None
    routes = {activity.loc_id for activity in activities if activity.parent_activity_id is None}
    meal_needs = defaultdict(set)
    other_uses = {start_id, end_id}
    for activity in activities:
        if activity.kind == "meal" and activity.origin == "system":
            meal_needs[activity.loc_id].update(activity.satisfies_meals)
        else:
            other_uses.add(activity.loc_id)
    single_meals = {identity: next(iter(needs)) for identity, needs in meal_needs.items()
                    if len(needs) == 1 and identity not in other_uses}
    # 一个地点上的所有活动都是某一项（如同一道菜）的候选时，记下这些项；两地共有其中一项就最多只会选一处，互相之间不查路程。
    only_items = {}
    for activity in activities:
        items = set(activity.satisfies_items)
        only_items[activity.loc_id] = only_items[activity.loc_id] & items if activity.loc_id in only_items else items
    for identity in (start_id, end_id):
        only_items[identity] = set()
    origins = (routes | {start_id}) - {None}
    destinations = (routes | {end_id}) - {None}
    # 虚拟起点只在 origins、虚拟终点只在 destinations。另一端若也是实际活动地点，仍需保留它的站间路段。
    if start_id != end_id and not (is_open_endpoint(start_id) or is_open_endpoint(end_id)):
        origins.discard(end_id)
        destinations.discard(start_id)
    return [(origin, destination) for origin in sorted(origins) for destination in sorted(destinations)
            if origin != destination and (origin not in single_meals or single_meals[origin] != single_meals.get(destination))
            and not only_items.get(origin, set()) & only_items.get(destination, set())]


def classify_transfer_gaps(snapshot, entries, required_options):
    gaps = [gap for gap in snapshot["gaps"] if gap["field"] == "transfer"]
    if not gaps:
        return
    must_items = {entry["item_id"] for entry in entries if entry["priority"] == "must"}
    fixed_options = {identity for options in required_options for identity in options}
    required_stops = {(row["date"], row["parent_activity_id"] or row["activity_id"]) for row in snapshot["activities"]
                      if row["activity_id"] in fixed_options or must_items.intersection(row["satisfies_items"])}
    required_locations = defaultdict(set)
    for row in snapshot["activities"]:
        if (row["date"], row["activity_id"]) in required_stops:
            required_locations[row["date"]].add(row["loc_id"])
    days = {day["date"]: day for day in snapshot["days"] if day}
    for gap in gaps:
        date_key = gap["date"]
        locations = required_locations[date_key]
        day = days.get(date_key)
        required_origin = gap["from_loc"] in locations or (day and gap["from_loc"] == day["start"]["loc_id"])
        required_destination = gap["to_loc"] in locations or (day and gap["to_loc"] == day["end"]["loc_id"])
        if required_origin and required_destination:
            gap["requirement"] = "blocking"


def transfer_blocks_insertion(snapshot, schedule, item_id):
    missing = {(gap["date"], gap["from_loc"], gap["to_loc"]) for gap in snapshot["gaps"]
               if gap["field"] == "transfer" and gap["requirement"] == "advisory"}
    if not missing:
        return False
    activities = {row["activity_id"]: row for row in snapshot["activities"]}
    selected = {row.activity_id for row in schedule}
    options = [row for row in activities.values() if item_id in row["satisfies_items"]]
    if any(option["parent_activity_id"] in selected for option in options):
        return False
    transfers = {(row.get("date") or snapshot["date"], row["from_loc"], row["to_loc"]): row
                 for row in snapshot["transfers"]}
    peak_days = {key[0] for key, leg in transfers.items() if leg.get("peak_extra_min")}
    rests = {rest["rest_id"]: rest.get("date") or snapshot["date"] for rest in snapshot.get("rests", [])}
    ordered = sorted(schedule, key=lambda row: row.start)
    blocked = False
    for day in snapshot["days"]:
        date_key = day["date"]
        # 每站：(开始, 结束, 地点, 紧跟的就地休息开始, 休息结束)；只有带晚高峰路段的日子才看休息。
        stops = [[day["window_start"], day["window_start"], day["start"]["loc_id"], None, None]]
        for row in ordered:
            activity = activities.get(row.activity_id)
            if activity and activity["date"] == date_key and not activity["parent_activity_id"]:
                stops.append([row.start, row.end, activity["loc_id"], None, None])
            elif date_key in peak_days and rests.get(row.activity_id) == date_key:
                if stops[-1][3] is None:
                    stops[-1][3] = row.start
                stops[-1][4] = row.end
        stops.append([day["window_end"], day["window_end"], day["end"]["loc_id"], None, None])
        for option in options:
            if option["date"] != date_key:
                continue
            stop = activities.get(option["parent_activity_id"]) if option["parent_activity_id"] else option
            if stop is None:
                continue
            for (_, left_end, origin, rest_start, rest_end), (right_start, _, destination, _, _) in pairwise(stops):
                incoming = (date_key, origin, stop["loc_id"])
                outgoing = (date_key, stop["loc_id"], destination)
                if any(leg[1] != leg[2] and leg not in transfers and leg not in missing for leg in (incoming, outgoing)):
                    continue
                before, after = transfers.get(incoming, {}), transfers.get(outgoing, {})
                back, back_extra = after.get("minutes", 0), after.get("peak_extra_min", 0)
                # 插在休息后；或插在上一站与它的休息之间，之后就地休息，休息完再去下一站。
                slots = [(rest_end or left_end, right_start - back, back_extra)]
                if rest_start is not None and rest_end + back + peak_extra(back_extra, rest_end) <= right_start:
                    slots.append((left_end, rest_start, 0))
                for departure, latest, maximum in slots:
                    earliest = departure + before.get("minutes", 0) + peak_extra(before.get("peak_extra_min", 0), departure)
                    if not fits_transfer_slot(stop, earliest, latest, maximum):
                        continue
                    if stop is not option and not fits_transfer_slot(option, earliest, latest, maximum):
                        continue
                    if incoming not in missing and outgoing not in missing:
                        return False
                    blocked = True
    return blocked


def fits_transfer_slot(activity, earliest, latest, outgoing_extra=0):
    start = max(earliest, activity["earliest_start"])
    if activity["fixed_start"] is not None:
        if start > activity["fixed_start"]:
            return False
        start = activity["fixed_start"]
    # 到达时刻随出发时刻不减，最早结束后仍赶不到下一站就放不下。
    finish = start + activity["duration_min"]
    return (finish <= activity["latest_end"] and finish + peak_extra(outgoing_extra, finish) <= latest
            and (activity["last_entry"] is None or start <= activity["last_entry"]))


class UnavailableTransferProvider:
    def estimate(self, origin: Location, destination: Location, modes: list[str], day: date) -> Gap:
        return Gap("provider_unavailable")


class FixtureTransferProvider:
    """Explicit synthetic estimates for tests; never selected by the production handler."""

    def __init__(self, estimates: dict[tuple[str, str], Estimate | Gap] | None = None, *, default_minutes: int | None = None):
        self.estimates = estimates or {}
        self.default_minutes = default_minutes
        self.calls: list[tuple[str, str, tuple[str, ...], date]] = []

    def estimate(self, origin: Location, destination: Location, modes: list[str], day: date) -> Estimate | Gap:
        self.calls.append((origin.loc_id, destination.loc_id, tuple(modes), day))
        pair = (origin.loc_id, destination.loc_id)
        if pair in self.estimates:
            return self.estimates[pair]
        if self.default_minutes is None:
            return Gap("fixture_missing")
        return Estimate(self.default_minutes, modes[0], {"kind": "fixture", "date": day.isoformat(), "pair": list(pair)})

    def locatable(self, location: Location) -> bool:
        # 合成测试的地点不一定带坐标，照样能给出估时
        return True
