import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, RootModel, model_validator
from pydantic_core import PydanticCustomError

from bianliang.content.diet import DietKey, exclusion_keys
from bianliang.planner.meals import MealName

BudgetCategory = Literal["tickets", "food", "local_transport", "lodging", "shopping", "other"]
ExpenseCategory = Literal[BudgetCategory, "intercity_transport"]
DEFAULT_CATEGORIES: list[BudgetCategory] = ["tickets", "food", "local_transport", "lodging"]


def budget_categories(categories: Iterable[ExpenseCategory] | None = None) -> list[BudgetCategory]:
    return [category for category in categories or () if category != "intercity_transport"] or DEFAULT_CATEGORIES.copy()


PositiveInt = Annotated[int, Field(strict=True, gt=0)]
NonnegativeInt = Annotated[int, Field(strict=True, ge=0)]
ClockTime = Annotated[str, Field(strict=True, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
EndTime = Annotated[str, Field(strict=True, pattern=r"^(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)$")]


def date_only(value: Any) -> date:
    if type(value) is date:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected an ISO calendar date")
    return date.fromisoformat(value)


CalendarDate = Annotated[date, BeforeValidator(date_only)]


class ValueModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Dates(ValueModel):
    start_date: CalendarDate
    end_date: CalendarDate

    @model_validator(mode="after")
    def check_span(self):
        if not 0 <= (self.end_date - self.start_date).days <= 2:
            raise PydanticCustomError("invalid_date_range", "Trip must span one to three consecutive days")
        return self


class TimeWindow(ValueModel):
    start: ClockTime
    end: EndTime

    @model_validator(mode="after")
    def check_order(self):
        if self.end <= self.start:
            raise PydanticCustomError("window_crosses_midnight", "End must be later than start on the same day")
        return self


class DayWindows(ValueModel):
    default: TimeWindow
    overrides: dict[CalendarDate, TimeWindow] = Field(default_factory=dict)


class Endpoint(ValueModel):
    place_id: str | None = None
    label: str
    lat: Annotated[float, Field(strict=True, ge=-90, le=90)] | None = None
    lon: Annotated[float, Field(strict=True, ge=-180, le=180)] | None = None
    coordinate_system: Literal["gcj02", "wgs84", "unknown"]
    address: str | None = Field(default=None, exclude_if=lambda value: value is None)
    poi_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    source: Literal["catalog", "amap_poi", "map_pick"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_coordinates(self):
        if (self.lat is None) != (self.lon is None):
            raise PydanticCustomError("coordinates_need_pair", "Latitude and longitude must be supplied together")
        if self.source in ("amap_poi", "map_pick") and (self.lat is None or self.coordinate_system != "gcj02"):
            raise PydanticCustomError("endpoint_requires_gcj02", "This endpoint source requires GCJ-02 coordinates")
        if self.source == "amap_poi" and not (self.poi_id or "").strip():
            raise PydanticCustomError("endpoint_requires_poi_id", "An Amap endpoint requires a POI ID")
        if self.source == "catalog" and not (self.place_id or "").strip():
            raise PydanticCustomError("endpoint_requires_place_id", "A catalog endpoint requires a place ID")
        return self


class PartyBreakdown(ValueModel):
    adult: NonnegativeInt | None = None
    child: NonnegativeInt | None = None
    senior: NonnegativeInt | None = None
    student: NonnegativeInt | None = None


class Party(ValueModel):
    size: Annotated[int, Field(strict=True, ge=1, le=20)]
    breakdown: PartyBreakdown | None = None

    @model_validator(mode="after")
    def check_breakdown(self):
        if self.breakdown is not None and sum(value or 0 for value in self.breakdown.model_dump().values()) != self.size:
            raise PydanticCustomError("party_breakdown_mismatch", "Breakdown must sum to party size")
        return self


class TransportModes(RootModel[list[Literal["walk", "transit", "taxi", "drive", "bike"]]]):
    root: Annotated[list[Literal["walk", "transit", "taxi", "drive", "bike"]], Field(min_length=1)]

    @model_validator(mode="after")
    def deduplicate(self):
        self.root = list(dict.fromkeys(self.root))
        return self


class Pace(RootModel[Literal["more", "balanced", "relaxed"]]):
    pass


class WalkingLimit(ValueModel):
    max_km: Annotated[float, Field(strict=True, gt=0)]


class FreeDays(RootModel[list[CalendarDate]]):
    root: Annotated[list[CalendarDate], Field(max_length=3)]

    @model_validator(mode="after")
    def unique_dates(self):
        self.root = sorted(set(self.root))
        return self


class RestWindow(TimeWindow):
    duration_min: PositiveInt


class Rest(ValueModel):
    needed: Annotated[bool, Field(strict=True)]
    windows: list[RestWindow] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_windows(self):
        if not self.needed and self.windows:
            raise PydanticCustomError("rest_windows_not_allowed", "No rest windows are allowed when rest is not needed")
        return self


class PlayEatFocus(RootModel[Literal["play", "eat", "balanced"]]):
    pass


class Spiciness(ValueModel):
    max: Literal["none", "mild", "hot"]


class TastePreferences(RootModel[list[Annotated[str, Field(max_length=40)]]]):
    root: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=20)]


class DietaryExclusion(ValueModel):
    text: str
    tag: str | None = None
    excludes: list[DietKey] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_keys(cls, entry):
        if isinstance(entry, dict):
            return {**entry, "excludes": list(exclusion_keys(entry))}
        return entry


class DietaryExclusions(RootModel[list[DietaryExclusion]]):
    root: Annotated[list[DietaryExclusion], Field(max_length=20)]


class Meal(ValueModel):
    date: CalendarDate
    meal: MealName
    required: bool = Field(default=False, strict=True)
    window: TimeWindow | None = None
    stay_min: PositiveInt | None = None


class SnackSubstitution(ValueModel):
    date: CalendarDate
    meal: MealName
    item_id: str


class MealAuthorizations(ValueModel):
    meals: list[Meal]
    snack_substitutions: list[SnackSubstitution] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_substitutions(self):
        meals = {(entry.date, entry.meal) for entry in self.meals}
        if any((entry.date, entry.meal) not in meals for entry in self.snack_substitutions):
            raise PydanticCustomError("substitution_needs_meal", "Snack substitution requires an authorized meal")
        return self


class Budget(ValueModel):
    amount_minor: PositiveInt
    currency: Literal["CNY"]
    per: Literal["person", "group"]
    period: Literal["day", "trip"]
    mode: Literal["total", "remaining"]
    categories: Annotated[list[BudgetCategory], Field(min_length=1)] = Field(default_factory=budget_categories)
    baseline_expense_revision: int | None = None

    @model_validator(mode="before")
    @classmethod
    def server_fields(cls, data):
        if isinstance(data, dict):
            data = {**data, "baseline_expense_revision": None}
            if data.get("currency") not in (None, "CNY"):
                raise PydanticCustomError("unsupported_currency", "Only CNY is supported")
            categories = data.get("categories")
            if isinstance(categories, (list, tuple, set, frozenset)) and categories:
                data["categories"] = budget_categories(categories)
        return data

    @model_validator(mode="after")
    def deduplicate_categories(self):
        self.categories = list(dict.fromkeys(self.categories))
        return self


class CrowdPreferences(ValueModel):
    avoid_crowds: Annotated[bool, Field(strict=True)] = False
    avoid_queues: Annotated[bool, Field(strict=True)] = False


class VisitDuration(ValueModel):
    minutes: Annotated[int, Field(strict=True, ge=10, le=600)]


class VisitDurations(RootModel[dict[str, VisitDuration]]):
    pass


class SessionPreference(ValueModel):
    date: CalendarDate | None = None
    window: TimeWindow


class SessionPreferences(RootModel[dict[str, SessionPreference]]):
    pass


class DayAssignments(RootModel[dict[str, CalendarDate]]):
    pass


class EntryAuthorization(ValueModel):
    place_id: str
    date: CalendarDate
    for_item_id: str


class EntryAuthorizations(RootModel[list[EntryAuthorization]]):
    pass


@dataclass(frozen=True)
class FieldSpec:
    value_model: type[BaseModel]
    key: bool = False
    allow_unlimited: bool = True
    strength: Literal["none", "soft", "variable"] = "none"


FIELD_REGISTRY: dict[str, FieldSpec] = {
    "dates": FieldSpec(Dates, key=True, allow_unlimited=False),
    "day_windows": FieldSpec(DayWindows, allow_unlimited=False),
    "start_point": FieldSpec(Endpoint, key=True, allow_unlimited=False),
    "end_point": FieldSpec(Endpoint, key=True, allow_unlimited=False),
    "party": FieldSpec(Party, key=True, allow_unlimited=False),
    "transport_modes": FieldSpec(TransportModes, allow_unlimited=False),
    "pace": FieldSpec(Pace, strength="soft"),
    "walking_limit": FieldSpec(WalkingLimit, strength="variable"),
    "rest": FieldSpec(Rest),
    "free_days": FieldSpec(FreeDays, strength="soft"),
    "play_eat_focus": FieldSpec(PlayEatFocus, strength="soft"),
    "spiciness": FieldSpec(Spiciness, strength="variable"),
    "taste_preferences": FieldSpec(TastePreferences, strength="soft"),
    "dietary_exclusions": FieldSpec(DietaryExclusions, strength="variable"),
    "meal_authorizations": FieldSpec(MealAuthorizations),
    "budget": FieldSpec(Budget, key=True, strength="variable"),
    "crowd_preferences": FieldSpec(CrowdPreferences, strength="soft"),
    "visit_durations": FieldSpec(VisitDurations),
    "entry_authorizations": FieldSpec(EntryAuthorizations),
    "session_preferences": FieldSpec(SessionPreferences, strength="variable"),
    "day_assignments": FieldSpec(DayAssignments),
}
