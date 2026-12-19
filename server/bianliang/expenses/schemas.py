from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from bianliang.requirements.fields import BudgetCategory, CalendarDate, ExpenseCategory
from bianliang.requirements.schemas import FieldValue, Provenance
from bianliang.workspace.schemas import RequestBody, Revision

Money = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
Outstanding = Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]


class ExpenseWrite(RequestBody):
    expected_expense_revision: Revision
    # 记住宿付款时游客看到的住宿版本；付款要记在哪家名下，靠它确认游客看到的就是现在定的那家。
    expected_lodging_revision: Revision | None = None
    kind: Literal["payment", "correction", "refund"]
    amount_minor: Money
    currency: str
    category: ExpenseCategory
    covered_dates: list[CalendarDate] = Field(default_factory=list)
    covered_item_id: str | None = None
    covered_label: str | None = None
    payment_scope: Literal["full", "partial"] | None = None
    outstanding_minor: Outstanding | None = None
    corrects_expense_id: UUID | None = None
    refund_of_expense_id: UUID | None = None
    provenance: Provenance


class ExpenseView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    expense_id: UUID
    trip_id: UUID
    expense_revision: int
    kind: Literal["payment", "correction", "refund"]
    amount_minor: int
    currency: Literal["CNY"]
    category: ExpenseCategory
    covered_dates: list[date]
    covered_item_id: str | None
    covered_label: str | None
    payment_scope: Literal["full", "partial"] | None
    outstanding_minor: int | None
    corrects_expense_id: UUID | None
    refund_of_expense_id: UUID | None
    provenance: dict[str, Any]
    created_at: datetime
    effective_amount_minor: int | None = None
    refunded_minor: int | None = None
    net_paid_minor: int | None = None


class EstimatedPending(BaseModel):
    state: Literal["known", "unknown"] = "unknown"
    reason: str | None = "no_candidate"
    known_total_minor: int | None = Field(default=None, exclude_if=lambda value: value is None)
    known_count: int = 0
    unknown_count: int | None = Field(default=None, exclude_if=lambda value: value is None)
    items: list[dict[str, Any]] = Field(default_factory=list, exclude_if=lambda value: not value)


class BudgetSummary(BaseModel):
    as_of: datetime
    requirement_revision: int
    expense_revision: int
    budget: FieldValue
    cap_minor: int | None
    cap_unknown_reason: Literal["budget_unset", "budget_unlimited", "party_size_missing", "dates_missing"] | None
    included_categories: list[BudgetCategory]
    paid_included_minor: int
    paid_excluded_by_category: dict[str, int]
    known_outstanding_minor: int
    unknown_outstanding: list[UUID]
    estimated_pending: EstimatedPending = Field(default_factory=EstimatedPending)
    remaining_minor: int | None
    estimated_total_minor: int | None = None
    complete: bool = False
    can_claim_within_hard_budget: bool = False
    notes: list[str]


class ExpenseList(BaseModel):
    expense_revision: int
    expenses: list[ExpenseView]


class ExpenseCreated(BaseModel):
    expense: ExpenseView
    expense_revision: int
    budget_summary: BudgetSummary
