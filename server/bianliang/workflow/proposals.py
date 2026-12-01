from copy import deepcopy
from datetime import UTC, date, datetime
from uuid import UUID

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from bianliang.content.models import CatalogItem, Program
from bianliang.content.repo import sessions_for_date
from bianliang.requirements import service as requirements
from bianliang.workspace.models import InterestSnapshot
from bianliang.workspace.service import get_trip
from bianliang.workflow.interests import apply_interest_changes
from bianliang.workflow.models import ChangeProposal
from bianliang.workflow.state import proposal_versions


def premise_status(session, premise):
    try:
        day = date.fromisoformat(premise["date"])
        if premise["window_end"] <= premise["window_start"]:
            return "failed", {"reason": "invalid_window"}
    except (ValueError, KeyError, TypeError):
        return "failed", {"reason": "invalid_date"}
    item = session.get(CatalogItem, premise["item_id"])
    if item is None or item.item_type != "program" or item.publish_status != "published":
        return "failed", {"reason": "program_unavailable"}
    program = session.get(Program, item.program_id)
    if program is None or program.planning_status != "reference":
        return "failed", {"reason": "program_unavailable"}
    data = sessions_for_date(session, item.program_id, day)
    rows = [row for row in data["items"] if row["status"]["planning_status"] == "reference"]
    for row in rows:
        if row["starts_at"] and row["status"]["business_status"] == "active":
            clock = row["starts_at"].strftime("%H:%M")
            if premise["window_start"] <= clock < premise["window_end"]:
                return "satisfied", {"session_id": row["session_id"], "date": str(day),
                                     "validation_status": row["status"]["validation_status"], "scope": "published_session_exists",
                                     **({"schedule_basis": "regular", "schedule_note": row["schedule_note"]}
                                        if row["schedule_basis"] == "regular" else {})}
    if not rows or any(row["status"]["business_status"] not in ("active", "cancelled") for row in rows):
        return "pending", {"reason": "sessions_for_date_or_time_missing", "date": str(day)}
    return "failed", {"reason": "no_session_in_window", "date": str(day)}


def proposal_view(row):
    return jsonable_encoder({key: getattr(row, key) for key in (
        "proposal_id", "trip_id", "kind", "payload", "group_id", "premise", "premise_status", "status",
        "expected_versions", "source_turn_id", "accepted_at", "created_at", "updated_at", "conflict_report_id",
        "validation_status", "trial_job_id", "trial_candidate_id", "trial_result")})


def open_proposals(session, trip_id):
    if trip_id is None:
        return []
    return [proposal_view(row) for row in session.scalars(select(ChangeProposal).where(
        ChangeProposal.trip_id == trip_id, ChangeProposal.status == "open").order_by(ChangeProposal.created_at, ChangeProposal.proposal_id))]


def confirm_proposal(session, trip_id, proposal_id, owner, body):
    trip = get_trip(session, trip_id, owner, lock=True)
    selected = session.scalar(select(ChangeProposal).where(ChangeProposal.trip_id == trip_id,
                 ChangeProposal.proposal_id == proposal_id).with_for_update().execution_options(populate_existing=True))
    if selected is None:
        raise HTTPException(404, "proposal_not_found")
    replay = session.scalar(select(ChangeProposal).where(ChangeProposal.trip_id == trip_id,
                                                         ChangeProposal.idempotency_key == body.idempotency_key))
    request = body.model_dump(mode="json")
    if replay:
        if replay.receipt["proposal_id"] != str(proposal_id) or replay.receipt["request"] != request:
            raise HTTPException(409, "idempotency_key_reused")
        return replay.receipt["response"]
    if selected.kind == "conflict_adjustment":
        from bianliang.workflow.conflict_acceptance import confirm_adjustments

        return confirm_adjustments(session, trip, selected, owner, body)
    if body.combine_with or body.new_value is not None:
        raise HTTPException(422, "invalid_proposal_combination")
    rows = [selected] if selected.group_id is None else list(session.scalars(select(ChangeProposal).where(
        ChangeProposal.trip_id == trip_id, ChangeProposal.group_id == selected.group_id)
        .order_by(ChangeProposal.proposal_id).with_for_update().execution_options(populate_existing=True)))
    if any(row.status != "open" for row in rows):
        raise HTTPException(409, "proposal_not_open")
    expected = {"basket_revision": body.expected_basket_revision,
                "interest_snapshot_id": str(body.expected_interest_snapshot_id) if body.expected_interest_snapshot_id else None,
                "requirement_revision": body.expected_requirement_revision}
    if any(row.expected_versions != expected for row in rows) or expected != proposal_versions(trip):
        raise HTTPException(409, "proposal_stale")
    if selected.kind == "coverage_exception":
        from bianliang.workflow.coverage import confirm_exception

        return confirm_exception(session, trip, selected, owner, body, expected)
    if any(row.group_id and row.premise_status != "satisfied" for row in rows):
        raise HTTPException(409, "premise_not_satisfied")
    if selected.group_id and premise_status(session, selected.premise)[0] != "satisfied":
        raise HTTPException(409, "premise_not_satisfied")
    rows.sort(key=lambda row: row.payload.get("action_order", 0))
    before = requirements.current_document(session, trip)
    interests, changes = [], []
    for row in rows:
        if row.kind == "relax_requirement":
            raw = deepcopy(row.payload["change"])
            raw.pop("quote", None)
            raw.pop("part_quotes", None)
            raw["provenance"] = {"channel": "card", "proposal_id": str(row.proposal_id)}
            changes.append(raw)
        else:
            interests.append(row.payload)
    free_period_notices = []
    if changes:
        revision = requirements.apply_changes(session, trip, trip.requirement_revision, changes,
                    proposal_ids=frozenset(row.proposal_id for row in rows if row.kind == "relax_requirement"),
                    defer_adjustment=True)
        if revision.rejected:
            raise HTTPException(409, "proposal_change_invalid")
        free_period_notices = revision.free_period_notices
    snapshot, adjustment = apply_interest_changes(session, trip, owner, interests, channel="card",
                                                  requirements_before=before if changes else None)
    session.flush()
    response = jsonable_encoder({"accepted_proposal_ids": [row.proposal_id for row in rows],
                "snapshot": {"snapshot_id": snapshot.snapshot_id, "entries": snapshot.entries,
                             "basket_revision": snapshot.basket_revision, "is_partial": snapshot.is_partial} if snapshot else None,
                "requirement_revision": trip.requirement_revision, "versions": proposal_versions(trip),
                **({"free_period_notices": free_period_notices} if free_period_notices else {}),
                "adjustment": adjustment, "job_id": adjustment.get("job_id") if adjustment else None,
                "needs_interest_confirmation": snapshot.is_partial if snapshot else (
                    trip.current_interest_snapshot_id is None or session.get(InterestSnapshot, trip.current_interest_snapshot_id).is_partial
                    or session.get(InterestSnapshot, trip.current_interest_snapshot_id).basket_revision != trip.basket_revision),
                "invalidations": {"reason": "inputs_changed", "previous_versions": expected}})
    for row in rows:
        row.status, row.accepted_at = "accepted", datetime.now(UTC)
    selected.idempotency_key = body.idempotency_key
    selected.receipt = {"proposal_id": str(proposal_id), "request": request, "response": response}
    session.flush()
    return response
