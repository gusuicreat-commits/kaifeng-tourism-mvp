from datetime import time
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from bianliang.requirements.fields import CalendarDate, Endpoint
from bianliang.workspace.schemas import RequestBody, Revision


class LodgingQuote(RequestBody):
    amount_minor: int | None = Field(default=None, strict=True, ge=0)
    unit: Literal["room_night"] = "room_night"
    known: bool = False
    price_basis: Literal["display_reference"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def known_amount(self):
        if self.known != (self.amount_minor is not None):
            raise ValueError("quote_known_amount_mismatch")
        if self.price_basis is not None and not self.known:
            raise ValueError("quote_price_basis_requires_amount")
        return self


class OvernightWrite(RequestBody):
    expected_lodging_revision: Revision
    kind: Literal["hotel_candidate", "user_booked", "custom_location"]
    place: Endpoint
    provider_snapshot_id: UUID | None = None
    quote: LodgingQuote = Field(default_factory=LodgingQuote)
    check_in_time: time | None = None
    check_out_time: time | None = None
    provenance: dict = Field(min_length=1)


class CommitmentWrite(RequestBody):
    expected_lodging_revision: Revision
    kind: Literal["booked_session", "held_ticket", "booked_activity"]
    item_id: str
    session_id: str | None = None
    ticket_product_id: str | None = None
    date: CalendarDate
    provenance: dict = Field(min_length=1)

    @model_validator(mode="after")
    def required_references(self):
        if self.kind == "booked_session" and self.session_id is None:
            raise ValueError("booked_session_requires_session")
        if self.kind == "held_ticket" and self.ticket_product_id is None:
            raise ValueError("held_ticket_requires_ticket")
        return self
