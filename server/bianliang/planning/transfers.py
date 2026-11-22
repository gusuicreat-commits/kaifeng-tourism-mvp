from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from bianliang.planner.contract import Location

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
