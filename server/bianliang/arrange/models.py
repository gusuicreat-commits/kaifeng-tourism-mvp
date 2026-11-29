from uuid import UUID

from sqlalchemy import ForeignKey, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class ArrangeReceipt(Base):
    __tablename__ = "arrange_receipts"

    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.trip_id", ondelete="CASCADE"), primary_key=True, index=True)
    card_id: Mapped[str] = mapped_column(String(90), primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(Uuid)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("planning_jobs.job_id", ondelete="CASCADE"), index=True)
    added_items: Mapped[list[dict]] = mapped_column(JSONB)
    requirement_revision: Mapped[int] = mapped_column(Integer)
