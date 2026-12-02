from uuid import UUID

from bianliang.workflow.budget import quoted
from bianliang.workspace.traveler_notes import (
    ADD_KIND, QUOTE_LIMIT, REMOVE_KIND, TURN_LIMIT, add_error, delete_note, insert_note, notes_for, text_error,
)


def quote_error(quote, text):
    if len(quote) > QUOTE_LIMIT:
        return "traveler_note_quote_too_long"
    if not quoted(quote, text):
        return "quote_not_in_message"
    return None


def note_input_error(note, text):
    if text_error(note.text):
        return "invalid_traveler_note_text"
    return quote_error(note.quote, text)


def note_identity(value):
    try:
        return UUID(value)
    except ValueError:
        return None


def apply_removals(session, trip, text, rows, allowed_ids, active, applied, rejected):
    for index, entry in rows:
        note_id = note_identity(entry.note_id)
        note = active.get(note_id) if note_id in allowed_ids else None
        reason = quote_error(entry.quote, text) or ("traveler_note_not_found" if note is None else None)
        if reason:
            rejected.append({"kind": "traveler_note_removals", "index": index, "reason": reason})
            continue
        delete_note(session, trip, note)
        del active[note_id]
        applied.append({"kind": REMOVE_KIND, "note_id": str(note_id), "note_text": note.text})


def apply_additions(session, trip, text, message_id, rows, active, applied, rejected):
    added = 0
    for index, entry in rows:
        reason = note_input_error(entry, text) or add_error(active.values(), entry.text, entry.quote)
        if not reason and added >= TURN_LIMIT:
            reason = "traveler_note_turn_limit"
        if reason:
            rejected.append({"kind": "traveler_notes", "index": index, "reason": reason})
            continue
        note = insert_note(session, trip, entry.text, quote=entry.quote, message_id=message_id)
        active[note.note_id] = note
        added += 1
        applied.append({"kind": ADD_KIND, "note_id": str(note.note_id), "note_text": note.text})


def apply_traveler_notes(session, trip, text, message_id, additions, removals, context, applied, rejected):
    if not additions and not removals:
        return
    active = {note.note_id: note for note in notes_for(session, trip.trip_id)} if trip is not None else {}
    allowed_ids = {UUID(entry["note_id"]) for entry in context.get("traveler_notes", [])}
    apply_removals(session, trip, text, removals, allowed_ids, active, applied, rejected)
    apply_additions(session, trip, text, message_id, additions, active, applied, rejected)
