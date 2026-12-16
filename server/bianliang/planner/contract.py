from datetime import date as CalendarDate, timedelta
from typing import Annotated, Any, Literal, Mapping

from pydantic import MISSING, BaseModel, ConfigDict, Field, model_validator

from .meals import MealName

Minute = Annotated[int, Field(strict=True, ge=0, le=1440)]
Duration = Annotated[int, Field(strict=True, gt=0, le=1440)]
Group = Literal["play", "eat"]


def is_open_endpoint(loc_id):
    return loc_id in ("open:start_point", "open:end_point")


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


class DiningIdentity(ContractModel):
    vendor_id: str
    dish_id: str | None = None
    dish_ids: tuple[str, ...] = Field(default=(), exclude_if=lambda ids: not ids)

    def dishes(self):
        return self.dish_ids or ((self.dish_id,) if self.dish_id is not None else ())


class OccupiedDining(DiningIdentity):
    date: CalendarDate | None = None


class MealPick(ContractModel):
    list: str
    rank: int = Field(ge=1)
    dish: str


def _is_in_park_meal(kind: str | None, parent_activity_id: str | None) -> bool:
    return kind == "meal" and parent_activity_id is not None


def is_in_park_meal_row(row: Mapping[str, Any]) -> bool:
    return _is_in_park_meal(row.get("kind"), row.get("parent_activity_id"))


class Activity(ContractModel):
    activity_id: str
    date: CalendarDate | None = None
    kind: Literal["park_visit", "session", "visit", "food", "meal"]
    item_id: str | None
    satisfies_items: list[str]
    satisfies_meals: list[str] = Field(default_factory=list)
    dining: DiningIdentity | None = None
    meal_pick: MealPick | None = None
    meal_note: str | None = None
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
    policy_penalties: list[Literal["session_window_miss", "session_window_hit"]] = Field(default_factory=list)

    def is_in_park_meal(self) -> bool:
        return _is_in_park_meal(self.kind, self.parent_activity_id)

    @model_validator(mode="after")
    def fixed_interval(self):
        if (self.fixed_start is None) != (self.fixed_end is None):
            raise ValueError("fixed_interval_needs_pair")
        if self.fixed_start is not None and self.fixed_end - self.fixed_start != self.duration_min:
            raise ValueError("fixed_interval_duration")
        if self.kind == "session" and self.fixed_start is None:
            raise ValueError("session_needs_fixed_interval")
        if self.parent_activity_id and self.kind not in ("session", "visit", "meal"):
            raise ValueError("invalid_park_project")
        if self.parent_activity_id and self.kind == "meal" and (
                self.origin != "system" or len(self.satisfies_meals) != 1 or self.dining or self.meal_pick):
            raise ValueError("invalid_park_meal")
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
    peak_extra_min: int = Field(default=0, strict=True, ge=0, exclude_if=lambda minutes: minutes == 0)
    mode: str
    source_ref: dict[str, Any]
    walking_m: Annotated[int, Field(strict=True, ge=0)] | None = None
    known_cost_minor: int = Field(default=0, ge=0)


class MealNeed(ContractModel):
    need_id: str
    required: bool = Field(default=False, strict=True, exclude_if=lambda required: not required)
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
    default: bool = False
    preferred_window: tuple[Minute, Minute] | None = None
    optional: bool = False


class CoverageException(ContractModel):
    exception_id: str
    group: Group
    interest_snapshot_id: str
    status: Literal["active"]


class CostOption(ContractModel):
    ticket: str | None = None
    known_minor: int = Field(ge=0)
    covers: list[str] = Field(default_factory=list)
    validity_days: int = Field(default=1, ge=1, strict=True)
    held: bool = False
    price_known: bool = True
    reuse_only: bool = False


class CostRules(ContractModel):
    remaining_minor: int | None = None
    fixed_minor: int = Field(default=0, ge=0)
    activity_options: dict[str, list[CostOption]] = Field(default_factory=dict)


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
    occupied_dining: list[OccupiedDining] = Field(default_factory=list)
    rests: list[Rest] = Field(default_factory=list)
    pace: Literal["more", "balanced", "relaxed"] = "balanced"
    play_eat_focus: Literal["play", "eat", "balanced"] = "balanced"
    participating_groups: list[Group]
    interest_snapshot_id: str | None = None
    coverage_exceptions: list[CoverageException] = Field(default_factory=list)
    reduce_walking_dates: list[CalendarDate] = Field(default_factory=list, max_length=3)
    required_options: list[list[str]] = Field(default_factory=list)
    scoped_dates: bool = False
    is_replan: bool = False
    covered_items: list[str] = Field(default_factory=list)
    paid_items: list[str] = Field(default_factory=list)
    free_days: list[CalendarDate] = Field(default_factory=list)
    default_rest: bool = True
    walking_limit_m: int | None = Field(default=None, ge=0)
    walking_hard: bool = False
    cost_rules: CostRules | None = None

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
        if not set(self.free_days) <= dates:
            raise ValueError("free_days_outside_trip")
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
                if activity.kind == "meal" and (parent.entry_only or parent.loc_id != activity.loc_id):
                    raise ValueError("invalid_park_meal_parent")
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

    def walking_unknown(self, day):
        return any(transfer.walking_m is None and (transfer.date or self.day.date) == day
                   for transfer in self.transfers)

    def coverage_required(self):
        return not self.is_replan


def default_rests(day, remaining=60, reserved=(), preferred_window=None):
    if remaining <= 0:
        return []
    durations = (60, 30, 30) if remaining == 60 else (max(30, remaining),)
    identities = (f"rest:default:{day.date}:{index}" for index in range(len(reserved) + len(durations)))
    return [Rest(rest_id=identity, date=day.date,
                 window_start=day.window_start, window_end=day.window_end, duration_min=duration, default=True,
                 preferred_window=preferred_window)
            for identity, duration in zip((identity for identity in identities if identity not in reserved), durations)]


class ScheduledActivity(ContractModel):
    activity_id: str
    date: CalendarDate | None = None
    start: Minute
    end: Minute
    meal_need_id: str | None | MISSING = MISSING


class Conflict(ContractModel):
    involved_activity_ids: list[str]
    involved_items: list[str]
    constraints: list[str]
    explanation_facts: dict[str, Any]


class NotSelected(ContractModel):
    activity_id: str
    reason: str


class StageResult(ContractModel):
    name: str
    status: Literal['optimal', 'feasible', 'skipped'] = 'skipped'
    seconds: Annotated[float, Field(ge=0)] = 0
    budget_seconds: Annotated[float, Field(ge=0)] = 0
    value: int | None = None
    best_bound: int | None = None
    retained_incumbent: bool = False
    wall_limit_reached: bool = False


class PlannerResult(ContractModel):
    contract_version: Literal["1"] = "1"
    input_snapshot_id: str
    engine_version: str
    policy_version: str
    status: Literal["feasible", "proven_conflict", "not_found_yet", "unsupported", "invalid_input"]
    stop_reason: str
    solve_seconds: Annotated[float, Field(ge=0)]
    stage_report: list[StageResult] = Field(default_factory=list)
    objective: float | None = None
    schedule: list[ScheduledActivity] | None = None
    conflict: Conflict | None = None
    not_selected: list[NotSelected] = Field(default_factory=list)
    interest_reasons: dict[str, dict[str, Any]] = Field(default_factory=dict)
    meal_reasons: dict[str, Literal["meal_displaced_by_must"]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def result_shape(self):
        if (self.status == "feasible") != (self.schedule is not None):
            raise ValueError("schedule_requires_feasible")
        if (self.status == "proven_conflict") != (self.conflict is not None):
            raise ValueError("conflict_requires_proof")
        return self
