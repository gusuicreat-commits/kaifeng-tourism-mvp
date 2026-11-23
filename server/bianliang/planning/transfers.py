from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from bianliang.planner.contract import Activity, Location
from bianliang.providers.coordinates import distance_m, gcj02_point

TAXI_WAIT_MIN = 5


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
    origins = (routes | {start_id}) - {None}
    destinations = (routes | {end_id}) - {None}
    if start_id != end_id:
        origins.discard(end_id)
        destinations.discard(start_id)
    return [(origin, destination) for origin in sorted(origins) for destination in sorted(destinations)
            if origin != destination and (origin not in single_meals or single_meals[origin] != single_meals.get(destination))]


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
