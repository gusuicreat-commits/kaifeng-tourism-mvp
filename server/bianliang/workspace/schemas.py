from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from typing_extensions import TypedDict

from bianliang.content.schemas import ItemType

InterestGroup = Literal["play", "eat"]
Priority = Literal["must", "want", "backup"]
Revision = Annotated[int, Field(ge=0, strict=True)]
Rank = Annotated[int, Field(ge=1, strict=True)]


class TimingExpression(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(extra="forbid")

    date: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    trip_day: Annotated[int, Field(ge=1, le=3, strict=True)]
    start: Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
    end: Annotated[str, Field(pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")]
    date_label: str
    time_label: str


class NoteTiming(TypedDict):
    timing: TimingExpression
    quote: str


class Expression(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(extra="forbid")

    channel: Literal["card", "text", "voice"]
    quote: str
    timing: TimingExpression
    timing_quote: str
    quote_turn: Literal["previous"]


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTrip(RequestBody):
    city: Literal["kaifeng"] = "kaifeng"


class BasketItemWrite(RequestBody):
    expected_revision: Revision
    priority: Priority = "want"
    rank: Rank | None = None
    note: str | None = None
    expression: Expression = Field(default_factory=dict)
    # 游客点了备注时段的“按这个排”：保存前按此刻的备注和行程日期重认一遍，和页面上看到的不同就退回。
    from_note: Annotated[bool, Field(strict=True)] = False


class ConfirmInterests(RequestBody):
    expected_revision: Revision


class BasketItemView(BaseModel):
    source: Literal["user", "assistant_recommended"]
    item_id: str
    item_type: ItemType
    title: str
    priority: Priority
    priority_label: str
    rank: int | None
    note: str | None
    expression: dict[str, Any]
    added_revision: int
    updated_revision: int
    # 备注里识别出的时段与日期，游客确认前不参与规划。
    note_timing: NoteTiming | None = Field(default=None, exclude_if=lambda value: value is None)


class BasketGroup(BaseModel):
    must: list[BasketItemView] = Field(default_factory=list)
    want: list[BasketItemView] = Field(default_factory=list)
    backup: list[BasketItemView] = Field(default_factory=list)


class BasketView(BaseModel):
    play: BasketGroup
    eat: BasketGroup


class SnapshotRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    snapshot_id: UUID
    basket_revision: int
    created_at: datetime


class SnapshotEntry(BaseModel):
    item_id: str
    item_type: ItemType
    interest_group: InterestGroup
    priority: Priority
    rank: int | None
    title: str
    expression: dict[str, Any]


class SnapshotView(SnapshotRef):
    trip_id: UUID
    entries: list[SnapshotEntry]
    participating_groups: list[InterestGroup]


class LatestJobView(BaseModel):
    job_id: UUID
    status: str
    business_result: str | None
    is_current_input: bool


class FactsResume(BaseModel):
    state: Literal["none", "partial", "ready"] = "none"
    resolved: int = 0
    open_blocking: int = 0
    job_id: UUID | None = None


class TripView(BaseModel):
    trip_id: UUID
    city: str
    lifecycle: Literal["draft", "confirmed", "in_progress", "finished"]
    basket_revision: int
    needs_interest_confirmation: bool
    requirements: dict[str, Any]
    expense_revision: int
    lodging_revision: int = 0
    overnights: list[dict[str, Any]] = Field(default_factory=list)
    commitments: list[dict[str, Any]] = Field(default_factory=list)
    progress_version: int
    basket: BasketView
    current_interest_snapshot: SnapshotRef | None
    open_fact_gaps: int
    current_itinerary_version_id: UUID | None
    latest_job: LatestJobView | None = None
    latest_adjustment: LatestJobView | None = Field(default=None, exclude_if=lambda value: value is None)
    facts_resume: FactsResume = Field(default_factory=FactsResume)


class InterestConfirmationView(BaseModel):
    snapshot: SnapshotView
    trip: TripView
