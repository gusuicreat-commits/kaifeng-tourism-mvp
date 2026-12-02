from datetime import UTC, datetime
from unicodedata import normalize
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import TravelerNote


NOTE_LIMIT = 20
TEXT_LIMIT = 40
QUOTE_LIMIT = 120
TURN_LIMIT = 3
ADD_KIND = "traveler_note_added"
REMOVE_KIND = "traveler_note_removed"
NOTE_EFFECTS = {ADD_KIND, REMOVE_KIND}
NOTE_FIELDS = {"traveler_notes", "traveler_note_removals"}


def text_error(text):
    return not text.strip() or len(text.strip()) > TEXT_LIMIT or "\x00" in text


class ManualTravelerNote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: str = Field(max_length=TEXT_LIMIT)

    @field_validator("text", mode="before")
    @classmethod
    def trim(cls, value):
        if isinstance(value, str):
            if text_error(value):
                raise ValueError("invalid_traveler_note_text")
            return value.strip()
        return value


class TravelerNoteView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    note_id: UUID
    trip_id: UUID
    text: str
    quote: str | None
    source: str
    source_message_id: UUID | None
    created_at: datetime


def notes_for(session, trip_id):
    return list(session.scalars(select(TravelerNote).where(TravelerNote.trip_id == trip_id)
                                .order_by(TravelerNote.created_at, TravelerNote.note_id)))


def normalized_text(text):
    return "".join(normalize("NFKC", text).casefold().split())


def add_error(notes, text, quote=None):
    key = normalized_text(text)
    quote_key = "".join(quote.split()) if quote else None
    if any(normalized_text(note.text) == key or (quote_key and note.quote and "".join(note.quote.split()) == quote_key)
           for note in notes):
        return "traveler_note_duplicate"
    if len(notes) >= NOTE_LIMIT:
        return "traveler_note_limit"
    return None


def insert_note(session, trip, text, *, quote=None, message_id=None):
    note = TravelerNote(trip_id=trip.trip_id, text=text.strip(), quote=quote, source_message_id=message_id,
                        source="chat" if message_id is not None else "manual")
    session.add(note)
    trip.updated_at = datetime.now(UTC)
    session.flush()
    return note


def add_manual_note(session, trip, text):
    if reason := add_error(notes_for(session, trip.trip_id), text):
        raise WorkspaceError(409, reason)
    return insert_note(session, trip, text)


def delete_note(session, trip, note):
    session.delete(note)
    trip.updated_at = datetime.now(UTC)


def remove_manual_note(session, trip, note_id):
    note = next((note for note in notes_for(session, trip.trip_id) if note.note_id == note_id), None)
    if note is None:
        raise WorkspaceError(404, "traveler_note_not_found")
    delete_note(session, trip, note)
