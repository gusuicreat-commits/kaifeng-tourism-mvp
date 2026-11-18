from datetime import date as CalendarDate, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .meals import MealName

Minute = Annotated[int, Field(strict=True, ge=0, le=1440)]
Duration = Annotated[int, Field(strict=True, gt=0, le=1440)]
Group = Literal["play", "eat"]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class StayExtension(ContractModel):
    activity_id: str = Field(strict=True, min_length=1)
    minutes: int = Field(strict=True, gt=0, le=1440)
    quote: str = Field(strict=True, min_length=1)


class Budget(ContractModel):
    max_seconds: Annotated[float, Field(gt=0)]
    workers: Annotated[int, Field(strict=True, ge=1, le=32)]


class Location(ContractModel):
    loc_id: str
    place_id: str | None
    label: str
    lon: Annotated[float, Field(ge=-180, le=180)] | None = None
    lat: Annotated[float, Field(ge=-90, le=90)] | None = None
    coordinate_system: str = "unknown"


class Day(ContractModel):
    date: CalendarDate
    window_start: Minute
    window_end: Minute
    start: Location
    end: Location

    @model_validator(mode="after")
    def ordered_window(self):
        if self.window_start >= self.window_end:
            raise ValueError("day_window_order")
        return self


class InterestTiming(ContractModel):
    date: CalendarDate | None = None
    start: Minute | None = None
    end: Minute | None = None

    @model_validator(mode="after")
    def valid_window(self):
        if self.end is not None and (self.start is None or self.end <= self.start):
            raise ValueError("invalid_interest_window")
        return self


class Interest(ContractModel):
    item_id: str
    item_type: Literal["place", "program", "food", "vendor"]
    group: Group
    priority: Literal["must", "want", "backup"]
    rank: Annotated[int, Field(strict=True, ge=1)] | None = None
    timing: InterestTiming | None = None


class Cost(ContractModel):
    amount_minor: Annotated[int, Field(strict=True, ge=0)] | None = None
    unit: str = "unknown"
    known: bool = False
    reason: str | None = None
    quantity: int = 1
    covered_by: str | None = None

    @model_validator(mode="after")
    def known_amount(self):
        if self.known != (self.amount_minor is not None):
            raise ValueError("cost_known_amount_mismatch")
        return self


class Activity(ContractModel):
    activity_id: str
    date: CalendarDate | None = None
    kind: Literal["park_visit", "session", "visit", "food", "meal"]
    item_id: str | None
    satisfies_items: list[str]
    satisfies_meals: list[str] = Field(default_factory=list)
    loc_id: str
    parent_activity_id: str | None = None
    park_base_min: int | None = Field(default=None, ge=1, le=1440)
    park_empty_min: int | None = Field(default=None, ge=1, le=1440)
    park_duration_fixed: bool = False
    admission_deadline: Minute | None = None
    fixed_start: Minute | None = None
    fixed_end: Minute | None = None
    earliest_start: Minute
    latest_end: Minute
    last_entry: Minute | None = None
    duration_min: Duration
    optional: bool = True
    origin: Literal["basket", "system"]
    cost: Cost = Field(default_factory=Cost)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    entry_only: bool = False
    policy_penalties: list[Literal["session_window_miss"]] = Field(default_factory=list)

    @model_validator(mode="after")
    def fixed_interval(self):
        if (self.fixed_start is None) != (self.fixed_end is None):
            raise ValueError("fixed_interval_needs_pair")
        if self.fixed_start is not None and self.fixed_end - self.fixed_start != self.duration_min:
            raise ValueError("fixed_interval_duration")
        if self.kind == "session" and self.fixed_start is None:
            raise ValueError("session_needs_fixed_interval")
        if self.parent_activity_id and self.kind not in ("session", "visit"):
            raise ValueError("invalid_park_project")
        if self.park_base_min is not None and (self.kind != "park_visit" or self.entry_only):
            raise ValueError("invalid_park_base")
        if (self.park_base_min is None) != (self.park_empty_min is None):
            raise ValueError("incomplete_park_duration")
        if self.park_duration_fixed and (self.kind != "park_visit" or self.entry_only or self.park_base_min is not None):
            raise ValueError("invalid_user_park_duration")
        if self.admission_deadline is not None and (self.fixed_start is None or self.admission_deadline > self.fixed_start):
            raise ValueError("invalid_admission_deadline")
        if self.earliest_start >= self.latest_end:
            raise ValueError("opening_window_order")
        if self.entry_only and (self.kind != "park_visit" or self.origin != "system" or self.satisfies_items):
            raise ValueError("entry_only_is_not_interest")
        return self


class Transfer(ContractModel):
    date: CalendarDate | None = None
    from_loc: str
    to_loc: str
    minutes: Annotated[int, Field(strict=True, ge=0)]
    mode: str
    source_ref: dict[str, Any]
    walking_m: Annotated[int, Field(strict=True, ge=0)] | None = None


class MealNeed(ContractModel):
    need_id: str
    date: CalendarDate
    meal: MealName
    window_start: Minute
    window_end: Minute
    stay_min: Duration


class Rest(ContractModel):
    rest_id: str
    date: CalendarDate | None = None
    window_start: Minute
    window_end: Minute
    duration_min: Duration


class CoverageException(ContractModel):
    exception_id: str
    group: Group
    interest_snapshot_id: str
    status: Literal["active"]


class PlannerInput(ContractModel):
    contract_version: Literal["1"] = "1"
    input_snapshot_id: str
    policy_version: str
    budget: Budget
    day: Day
    days: list[Day] = Field(default_factory=list, max_length=3)
    interests: list[Interest]
    activities: list[Activity]
    transfers: list[Transfer]
    meal_needs: list[MealNeed] = Field(default_factory=list)
    rests: list[Rest] = Field(default_factory=list)
    pace: Literal["more", "balanced", "relaxed"] = "balanced"
    play_eat_focus: Literal["play", "eat", "balanced"] = "balanced"
    participating_groups: list[Group]
    interest_snapshot_id: str | None = None
    coverage_exceptions: list[CoverageException] = Field(default_factory=list)
    reduce_walking_dates: list[CalendarDate] = Field(default_factory=list, max_length=3)
    required_options: list[list[str]] = Field(default_factory=list)
    scoped_dates: bool = False

    @model_validator(mode="after")
    def references(self):
        days = self.days or [self.day]
        if days[0] != self.day or any(right.date <= left.date or (not self.scoped_dates and right.date != left.date + timedelta(days=1))
                                     for left, right in zip(days, days[1:])):
            raise ValueError("days_must_be_consecutive")
        dates = {day.date for day in days}
        if any(row.interest_snapshot_id != self.interest_snapshot_id or row.group not in self.participating_groups
               for row in self.coverage_exceptions):
            raise ValueError("coverage_exception_snapshot_mismatch")
        if not set(self.reduce_walking_dates) <= dates:
            raise ValueError("walking_scope_outside_days")
        ids = [activity.activity_id for activity in self.activities] + [rest.rest_id for rest in self.rests]
        items = {item.item_id for item in self.interests}
        needs = {meal.need_id for meal in self.meal_needs}
        activities = {activity.activity_id: activity for activity in self.activities}
        if len(ids) != len(set(ids)) or len(items) != len(self.interests) or len(needs) != len(self.meal_needs):
            raise ValueError("duplicate_identity")
        for activity in self.activities:
            if not set(activity.satisfies_items) <= items or not set(activity.satisfies_meals) <= needs:
                raise ValueError("unknown_satisfaction_reference")
            if activity.parent_activity_id:
                parent = activities.get(activity.parent_activity_id)
                if parent is None or parent.kind != "park_visit":
                    raise ValueError("invalid_session_parent")
                if (parent.date or self.day.date) != (activity.date or self.day.date):
                    raise ValueError("session_parent_date")
        if any((row.date or self.day.date) not in dates for row in [*self.activities, *self.rests, *self.transfers]):
            raise ValueError("object_date_outside_trip")
        if len(days) > 1 and any(row.date is None for row in [*self.activities, *self.rests, *self.transfers]):
            raise ValueError("multiday_requires_object_dates")
        if any(not options or not set(options) <= activities.keys() for options in self.required_options):
            raise ValueError("invalid_required_options")
        if any(meal.date not in dates for meal in self.meal_needs):
            raise ValueError("meal_date_mismatch")
        pairs = [(transfer.date, transfer.from_loc, transfer.to_loc) for transfer in self.transfers]
        if len(pairs) != len(set(pairs)):
            raise ValueError("duplicate_transfer")
        return self

    @property
    def trip_days(self):
        return self.days or [self.day]


class ScheduledActivity(ContractModel):
    activity_id: str
    date: CalendarDate | None = None
    start: Minute
    end: Minute


class Conflict(ContractModel):
    involved_activity_ids: list[str]
    involved_items: list[str]
    constraints: list[str]
    explanation_facts: dict[str, Any]


class NotSelected(ContractModel):
    activity_id: str
    reason: str


class PlannerResult(ContractModel):
    contract_version: Literal["1"] = "1"
    input_snapshot_id: str
    engine_version: str
    policy_version: str
    status: Literal["feasible", "proven_conflict", "not_found_yet", "unsupported", "invalid_input"]
    stop_reason: str
    solve_seconds: Annotated[float, Field(ge=0)]
    objective: float | None = None
    schedule: list[ScheduledActivity] | None = None
    conflict: Conflict | None = None
    not_selected: list[NotSelected] = Field(default_factory=list)

    @model_validator(mode="after")
    def result_shape(self):
        if (self.status == "feasible") != (self.schedule is not None):
            raise ValueError("schedule_requires_feasible")
        if (self.status == "proven_conflict") != (self.conflict is not None):
            raise ValueError("conflict_requires_proof")
        return self
