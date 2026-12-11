from datetime import date as Date, datetime
from typing import Any, Literal

from pydantic import BaseModel

from bianliang.planner.meals import MealPeriod

ItemType = Literal["place", "program", "food", "vendor"]


class FactStatus(BaseModel):
    planning_status: str
    validation_status: str
    is_demo: bool
    business_status: str
    publish_status: str


class SourceRef(BaseModel):
    source_id: str
    name: str
    source_type: str
    url: str | None


class FactRef(BaseModel):
    status: FactStatus
    sources: list[SourceRef]


class FactView(FactRef):
    revision: int
    verification_method: str | None
    verified_at: datetime | None
    reviewer: str | None
    rights_status: str
    effective_from: datetime | None
    effective_to: datetime | None
    observed_at: datetime | None
    planning_note: str | None
    unresolved_refs: dict[str, Any]
    legacy_kind: str | None
    legacy_id: str | None
    created_at: datetime
    updated_at: datetime


class Media(BaseModel):
    media_id: str | None = None
    kind: Literal["image", "video"]
    path: str
    caption: str | None = None
    description: str | None = None
    source: str | None = None
    source_page_url: str | None = None
    publisher: str | None = None
    author: str | None = None
    rights_status: str | None = None
    publication_status: str | None = None
    validation_status: str | None = None
    usage_scope: str | None = None
    notes: str | None = None
    order: int | None = None
    attached_via: Literal["parent_place"] | None = None
    original_target: str | None = None


class PlaceRef(FactRef):
    place_id: str
    name: str
    has_coordinates: bool
    longitude: float | None
    latitude: float | None
    coordinate_system: str
    address: str | None


class DataLevel(BaseModel):
    has_coordinates: bool
    has_description: bool
    has_media: bool


class CatalogFields(BaseModel):
    item_id: str
    item_type: ItemType
    title: str
    category: str | None
    summary: str | None


class CatalogSummary(CatalogFields, FactRef):
    cover: Media | None
    place: PlaceRef | None
    data_level: DataLevel
    vendor_count: int | None = None
    program_count: int | None = None


class CatalogPage(BaseModel):
    items: list[CatalogSummary]
    total: int


class PlaceFields(FactView):
    place_id: str
    name: str
    place_type: str
    parent_place_id: str | None
    address: str | None
    aliases: list[str]
    description: str | None
    notes: str | None
    latitude: float | None
    longitude: float | None
    coordinate_system: str
    external_poi_id: str | None
    business_hours_text: str | None
    price_band_text: str | None
    suggested_stay_min: int | None
    superseded_by: str | None


class EntranceView(FactView):
    entrance_id: str
    place_id: str
    entrance_place_id: str | None
    direction: str | None


class HighlightView(FactView):
    highlight_id: str
    place_id: str
    name: str
    category: str | None
    description: str | None
    sort_order: int | None
    media: list[Media]


class FacilityView(FactView):
    facility_id: str
    place_id: str
    name: str
    category: str | None
    description: str | None


class CatalogLink(BaseModel):
    item_id: str
    title: str


class StageProgram(BaseModel):
    program_id: str
    name: str
    item_id: str | None
    seen_on: Date | None
    basis: Literal["dated", "regular"]


class CatalogStage(BaseModel):
    stage_place_id: str
    stage_name: str
    programs: list[StageProgram]


class CatalogStages(BaseModel):
    place_id: str
    stages: list[CatalogStage]


class ParkSession(BaseModel):
    schedule_basis: Literal["dated", "regular"]
    schedule_note: str | None = None
    session_id: str
    business_date: Date
    starts_at: datetime
    ends_at: datetime | None
    stage_name: str | None
    estimated_minutes: int | None


class ProgramBrief(FactRef):
    program_id: str
    place_id: str | None
    name: str
    stage_name: str | None
    schedule_text: str | None
    item_id: str | None = None
    sessions: list[ParkSession] | None = None


class SessionView(FactView):
    schedule_basis: Literal["dated", "regular"]
    schedule_note: str | None = None
    session_id: str
    program_id: str
    stage_place_id: str | None
    business_date: Date
    starts_at: datetime | None
    ends_at: datetime | None
    admission_deadline: datetime | None


class SessionsView(BaseModel):
    date: Date
    items: list[SessionView]
    availability: Literal["listed", "no_sessions_for_date", "no_sessions_in_window", "regular_show_schedule_conflict", "park_closed"]
    nearest_known_dates: list[Date]


class OpeningRuleView(FactView):
    rule_id: str
    basis: Literal["dated", "regular"]
    segment: int | None = None
    closed: bool
    rule_ids: list[str]
    place_id: str
    business_date: Date | None
    opens_at: datetime | None
    closes_at: datetime | None
    last_entry_at: datetime | None
    reentry: str
    reservation: str
    ticket_required: bool | None
    ticket_scope: str | None
    raw_text: str | None


class OpeningView(BaseModel):
    date: Date
    items: list[OpeningRuleView]
    availability: Literal["listed", "no_rule_for_date"]
    hours_text: str | None
    hours_text_note: str | None


class PlaceDetail(PlaceFields, CatalogFields):
    dated_ticket_notes: list[str]
    media: list[Media]
    entrances: list[EntranceView]
    highlights: list[HighlightView]
    facilities: list[FacilityView]
    programs: list[ProgramBrief]
    opening: OpeningView


class ProgramTicketInclusionView(FactRef):
    inclusion_id: str
    inclusion_status: Literal["included_in_park_ticket", "separate_ticket"]
    ticket_product_id: str | None
    ticket_product_name: str | None
    evidence_note: str | None


class ProgramDetail(FactView, CatalogFields):
    dated_ticket_notes: list[str]
    media: list[Media]
    program_id: str
    place_id: str | None
    name: str
    aliases: list[str]
    description: str | None
    notes: str | None
    stage_name: str | None
    schedule_text: str | None
    place: PlaceRef | None
    park: CatalogLink | None = None
    sessions: SessionsView
    ticket_inclusions: list[ProgramTicketInclusionView] = []


class SupplyView(FactRef):
    supply_id: str
    vendor_id: str
    vendor_name: str
    place: PlaceRef | None
    evidence_note: str | None
    planning_note: str | None
    address: str | None
    price_band_text: str | None
    opening: OpeningView | None


class FoodDetail(FactView, CatalogFields):
    media: list[Media]
    food_id: str
    name: str
    aliases: list[str]
    description: str | None
    supplies: list[SupplyView]


class SupplyRef(FactRef):
    supply_id: str
    evidence_note: str | None
    planning_note: str | None


class FoodLink(FactRef):
    food_id: str
    name: str
    aliases: list[str]
    description: str | None
    supply: SupplyRef


class VendorDetail(FactView, CatalogFields):
    media: list[Media]
    vendor_id: str
    place_id: str | None
    cuisine: str | None
    business_hours_text: str | None
    meal_periods: list[MealPeriod]
    meal_periods_raw: list[str]
    signature_dishes: list[str]
    taste_tags: list[str]
    spiciness: Literal["none", "mild", "hot"] | None
    price_band_text: str | None
    external_poi_id: str | None
    place: PlaceRef | None
    foods: list[FoodLink]
    opening: OpeningView | None


CatalogDetail = PlaceDetail | ProgramDetail | FoodDetail | VendorDetail


class HealthView(BaseModel):
    status: Literal["ok"] = "ok"
    database: Literal["ok", "unavailable"]
