from typing import Literal
from uuid import UUID

from pydantic import Field

from bianliang.workspace.schemas import RequestBody, Revision


class PageContext(RequestBody):
    route: str
    item_id: str | None = None
    date: str | None = None


class SendMessage(RequestBody):
    conversation_id: UUID | None = None
    trip_id: UUID | None = None
    event_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=12000)
    channel: Literal["text", "voice"] = "text"
    page_context: PageContext | None = None


class ConfirmProposal(RequestBody):
    idempotency_key: str = Field(min_length=1, max_length=200)
    expected_basket_revision: Revision
    expected_interest_snapshot_id: UUID | None
    expected_requirement_revision: Revision
    combine_with: list[UUID] = Field(default_factory=list, max_length=9)
    new_value: dict | None = None
