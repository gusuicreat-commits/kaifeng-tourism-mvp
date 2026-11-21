"""Free tour = max(base, min(reference, stay - projects - transitions)).

Wait = stay - projects - transitions - free tour.
F17-fix2: 680 minutes, 190 in projects, 30 in transitions, and a 240-minute
reference leave 240 minutes of free tour and 220 minutes of wait.
"""

from dataclasses import dataclass
from typing import Sequence

from .policy import POLICY


@dataclass(frozen=True)
class ParkTime:
    base: int
    reference: int
    free_tour: int
    transition: int
    wait: int


def reference_minutes(base: int, empty: int | None) -> int:
    return max(base, empty or base)


def per_move_minutes() -> int:
    return POLICY.in_park_transition_min


def transition_minutes(project_count: int) -> int:
    return per_move_minutes() * max(0, project_count - 1)


def breakdown(minutes: int, base: int, empty: int | None, project_minutes: Sequence[int]) -> ParkTime:
    reference = reference_minutes(base, empty)
    transition = transition_minutes(len(project_minutes))
    remaining = minutes - sum(project_minutes) - transition
    free_tour = max(base, min(reference, remaining))
    return ParkTime(base, reference, free_tour, transition, remaining - free_tour)
