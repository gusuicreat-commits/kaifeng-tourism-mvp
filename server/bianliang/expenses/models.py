from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Integer, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class ExpenseRecord(Base):
    __tablename__ = "expense_records"
    __table_args__ = (
        UniqueConstraint("trip_id", "expense_revision", name="uq_expense_revision"),
        CheckConstraint("expense_revision >= 1", name="ck_expense_revision"),
        CheckConstraint("kind IN ('payment', 'correction', 'refund')", name="ck_expense_kind"),
        CheckConstraint("amount_minor > 0", name="ck_expense_amount"),
        CheckConstraint("currency = 'CNY'", name="ck_expense_currency"),
        CheckConstraint(
            "category IN ('tickets', 'food', 'local_transport', 'lodging', 'intercity_transport', 'shopping', 'other')",
            name="ck_expense_category",
        ),
        CheckConstraint(
            "(kind = 'payment' AND corrects_expense_id IS NULL AND refund_of_expense_id IS NULL) OR "
            "(kind = 'correction' AND corrects_expense_id IS NOT NULL AND refund_of_expense_id IS NULL) OR "
            "(kind = 'refund' AND corrects_expense_id IS NULL AND refund_of_expense_id IS NOT NULL)",
            name="ck_expense_reference",
        ),
        CheckConstraint(
            "(kind = 'refund' AND payment_scope IS NULL AND outstanding_minor IS NULL) OR "
            "(kind <> 'refund' AND payment_scope IS NOT NULL AND ("
            "(payment_scope = 'full' AND outstanding_minor IS NULL) OR "
            "(payment_scope = 'partial' AND (outstanding_minor IS NULL OR outstanding_minor >= 0))))",
            name="ck_expense_scope",
        ),
    )

    expense_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id"))
    expense_revision: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    covered_dates: Mapped[list[date]] = mapped_column(ARRAY(Date), default=list, server_default="{}")
    covered_item_id: Mapped[str | None] = mapped_column(ForeignKey("catalog_items.item_id"), index=True)
    covered_label: Mapped[str | None] = mapped_column(Text)
    # 住宿付款记在哪家名下：{入住日期: 那晚定的住宿}，记账时由后端按当时的住宿填；那晚还没定住宿时不记。
    covered_stays: Mapped[dict[str, dict] | None] = mapped_column(JSONB(none_as_null=True))
    payment_scope: Mapped[str | None] = mapped_column(Text)
    outstanding_minor: Mapped[int | None] = mapped_column(BigInteger)
    corrects_expense_id: Mapped[UUID | None] = mapped_column(ForeignKey("expense_records.expense_id"), index=True)
    refund_of_expense_id: Mapped[UUID | None] = mapped_column(ForeignKey("expense_records.expense_id"), index=True)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
