from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import json
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from bianliang.itinerary.errors import ItineraryError
from bianliang.content.models import FactEvidence, ProgramTicketInclusion, Source, TicketCoverage
from bianliang.content.repo import changed_regular_sessions
from bianliang.content.opening import matches_opening, opening_for_place
from bianliang.content.maintenance.records import PUBLICATION_LOCK
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion
from bianliang.itinerary.schemas import ConfirmationView, ConfirmItinerary
from bianliang.itinerary.view import current_time
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.service import invalidate_stale_jobs
from bianliang.planner.contract import is_in_park_meal_row
from bianliang.planning.availability import available_program_inclusions
from bianliang.planning.facts import TABLES, Facts, json_value
from bianliang.planning.meals import frozen_meal_content
from bianliang.planning.models import CandidatePlan
from bianliang.planning.prepare import value
from bianliang.planning.replan import open_start_before_departure
from bianliang.planning.review import review
from bianliang.requirements.service import current_document
from bianliang.workspace.api import transaction
from bianliang.workspace.lodging import confirm_recommended_stays
from bianliang.workspace.models import Trip
from bianliang.workspace.service import get_trip

CONTENT_FIELDS = ("day", "days", "weather", "interest_outcomes", "coverage", "meals", "costs", "assumptions")


def fingerprint(body: ConfirmItinerary) -> str:
    fields = body.model_dump(mode="json", exclude={"idempotency_key"})
    return sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def existing_receipt(session, trip_id, body):
    receipt = session.scalar(select(ConfirmationReceipt).where(
        ConfirmationReceipt.trip_id == trip_id, ConfirmationReceipt.idempotency_key == body.idempotency_key,
    ))
    if receipt is None:
        return None
    if receipt.request_fingerprint != fingerprint(body):
        raise ItineraryError(409, "idempotency_key_reused")
    return ConfirmationView(receipt=receipt, itinerary_version=session.get(ItineraryVersion, receipt.itinerary_version_id))


def fact_references(snapshot):
    return [{"type": kind, "id": identity, "revision": row["revision"],
             **({"key": [row["ticket_product_id"], row["covered_type"], row["covered_id"]]} if kind == "ticket_coverage" else {})}
            for kind, rows in sorted(snapshot["facts"].items()) for identity, row in sorted(rows.items())
            if "revision" in row]


def _row_dict(row):
    return {column.key: json_value(getattr(row, column.key)) for column in row.__table__.columns}


def _check_program_inclusion_freshness(session, snapshot, candidate):
    if candidate is not None:
        from bianliang.planning.replan import review_schedule

        schedule = [
            {**row, "date": row.get("date", day_row["date"])}
            for day_row in (candidate.days or [candidate.day])
            for row in day_row["activities"]
        ]
        activities = review_schedule(snapshot, schedule)
    else:
        activities = snapshot.get("activities", [])
    details = snapshot.get("activity_details", {})
    program_days = set()
    for row in activities:
        if row.get("kind") in ("rest", "unknown") or is_in_park_meal_row(row):
            continue
        detail = details.get(row["activity_id"], {})
        program_id = detail.get("program_id")
        if program_id:
            program_days.add((program_id, date.fromisoformat(row.get("date") or snapshot["date"])))
    if not program_days:
        return []
    program_ids = {program_id for program_id, _ in program_days}
    inclusions = session.scalars(
        select(ProgramTicketInclusion)
        .where(ProgramTicketInclusion.program_id.in_(program_ids))
        .execution_options(populate_existing=True)
    ).all()
    inclusion_ids = [row.inclusion_id for row in inclusions]
    evidences = (
        session.scalars(
            select(FactEvidence)
            .where(FactEvidence.object_type == "program_ticket_inclusion", FactEvidence.object_id.in_(inclusion_ids))
            .execution_options(populate_existing=True)
        ).all()
        if inclusion_ids else []
    )
    source_ids = {row.source_id for row in evidences}
    sources = (
        session.scalars(
            select(Source).where(Source.source_id.in_(source_ids)).execution_options(populate_existing=True)
        ).all()
        if source_ids else []
    )
    frozen_facts = Facts(snapshot.get("facts", {}))
    live_facts = Facts({
        "program_ticket_inclusion": {row.inclusion_id: _row_dict(row) for row in inclusions},
        "evidence": {str(row.evidence_id): _row_dict(row) for row in evidences},
        "source": {row.source_id: _row_dict(row) for row in sources},
    })
    seen = set()
    changes = []
    for program_id, day in sorted(program_days):
        frozen_effective = {
            row["inclusion_id"]: (row["revision"], row["inclusion_status"], row.get("ticket_product_id"))
            for row in available_program_inclusions(frozen_facts, program_id, day)
        }
        live_effective = {
            row["inclusion_id"]: (row["revision"], row["inclusion_status"], row.get("ticket_product_id"))
            for row in available_program_inclusions(live_facts, program_id, day)
        }
        for inclusion_id in sorted(frozen_effective.keys() | live_effective.keys()):
            if frozen_effective.get(inclusion_id) == live_effective.get(inclusion_id) or inclusion_id in seen:
                continue
            seen.add(inclusion_id)
            changes.append({
                "type": "program_ticket_inclusion",
                "id": inclusion_id,
                "expected_revision": frozen_effective[inclusion_id][0] if inclusion_id in frozen_effective else None,
                "current_revision": live_effective[inclusion_id][0] if inclusion_id in live_effective else None,
            })
    return changes


def check_freshness(session, refs, snapshot=None, candidate=None):
    changes = []
    for ref in refs:
        if ref["type"] != "ticket_coverage":
            continue
        current = session.get(TicketCoverage, tuple(ref["key"]), populate_existing=True)
        if current is None or current.revision != ref["revision"]:
            changes.append({"type": "ticket_coverage", "id": ref["id"], "expected_revision": ref["revision"],
                            "current_revision": current.revision if current else None})
    for kind, (model, identity) in TABLES.items():
        if kind == "program_ticket_inclusion" and snapshot is not None and candidate is not None:
            continue
        expected = {ref["id"]: ref["revision"] for ref in refs if ref["type"] == kind}
        if not expected:
            continue
        column = getattr(model, identity)
        identities = [int(value) if column.type.python_type is int else value for value in expected]
        current = {str(key): revision for key, revision in session.execute(
            select(column, model.revision).where(column.in_(identities)),
        )}
        changes.extend({"type": kind, "id": identity, "expected_revision": revision,
                        "current_revision": current.get(identity)}
                       for identity, revision in expected.items() if current.get(identity) != revision)
    if snapshot is not None:
        changes.extend(_check_program_inclusion_freshness(session, snapshot, candidate))
    if changes:
        raise ItineraryError(409, "facts_changed", changes=changes)


def check_status(candidate):
    if candidate.status == "draft":
        raise ItineraryError(422, "candidate_not_confirmable", issues=candidate.review.get("issues", []))
    if candidate.status != "confirmable":
        raise ItineraryError(409, "candidate_not_current")


def check_opening_selection(session, frozen, candidate):
    from bianliang.planning.replan import review_schedule

    schedule = [{**row, "date": row.get("date", day["date"])} for day in candidate.days or [candidate.day]
                for row in day["activities"]]
    selected = review_schedule(frozen, schedule)
    for day in {row["date"] for row in selected}:
        regular = [{**frozen["activity_details"].get(row["activity_id"], {}), "activity_id": row["activity_id"]}
                   for row in selected if row["date"] == day]
        if changed := changed_regular_sessions(session, date.fromisoformat(day), regular):
            raise ItineraryError(409, "facts_changed", activities=changed)
    for row in selected:
        detail = frozen["activity_details"].get(row["activity_id"], {})
        if not detail.get("opening_rule_id"):
            continue
        day = date.fromisoformat(row["date"])
        rules, _ = opening_for_place(session, detail["place_id"], day)
        if not any(matches_opening(rule, detail) for rule in rules):
            raise ItineraryError(409, "facts_changed", place_id=detail["place_id"], date=day.isoformat())


def precheck(session, trip_id, owner, body):
    candidate = session.scalar(select(CandidatePlan).join(Trip).where(
        CandidatePlan.candidate_id == body.candidate_id, CandidatePlan.trip_id == trip_id, Trip.owner_ref == owner,
    ).execution_options(populate_existing=True))
    if candidate is None:
        raise ItineraryError(404, "candidate_not_found")
    check_status(candidate)
    snapshot = session.get(PlanningInputSnapshot, candidate.input_snapshot_id)
    try:
        content = frozen_meal_content({"days": candidate.days, "day": candidate.day, "meals": candidate.meals}, snapshot.fact_snapshot)
        days = content["days"] or [content["day"]]
        schedule = [{key: row[key] for key in ("activity_id", "start", "end", "date", "meal_need_id") if key in row}
                    for day in days for row in day["activities"]]
        from bianliang.planning.replan import check_preserved, review_schedule

        from bianliang.planning.transfers import with_transfer_overrides

        frozen = with_transfer_overrides(snapshot.fact_snapshot, candidate.transfer_overrides)
        checked = review(frozen, review_schedule(frozen, schedule))
        issues = check_preserved(snapshot.fact_snapshot, days)
        if issues:
            checked = {"confirmable": False, "issues": [*checked["issues"], *issues]}
    except (ValidationError, KeyError, TypeError, ValueError):
        checked = {"confirmable": False, "issues": [{"code": "invalid_candidate_snapshot"}]}
    if not checked["confirmable"]:
        raise ItineraryError(422, "review_failed", issues=checked["issues"])
    refs = fact_references(snapshot.fact_snapshot)
    check_freshness(session, refs, snapshot.fact_snapshot, candidate)
    return candidate, snapshot, refs


def check_versions(trip, snapshot, body):
    if snapshot.replan_scope and snapshot.replan_scope != trip.replan_scope:
        raise ItineraryError(409, "inputs_changed", kind="version_conflict")
    if (trip.current_interest_snapshot_id != snapshot.interest_snapshot_id
            or trip.requirement_revision != snapshot.requirement_revision_no
            or trip.expense_revision != snapshot.expense_revision
            or trip.coverage_revision != snapshot.coverage_revision
            or trip.lodging_revision != snapshot.lodging_revision):
        raise ItineraryError(409, "inputs_changed", kind="version_conflict")
    if not (trip.current_itinerary_version_id == body.expected_base_itinerary_version_id == snapshot.base_itinerary_version_id):
        raise ItineraryError(409, "base_version_conflict", kind="version_conflict")
    if not (trip.progress_version == body.expected_progress_version == snapshot.progress_version):
        raise ItineraryError(409, "progress_changed", kind="version_conflict")


def publish(session, trip, candidate, snapshot, refs, body):
    previous = session.get(ItineraryVersion, trip.current_itinerary_version_id) if trip.current_itinerary_version_id else None
    content = {name: deepcopy(getattr(candidate, name)) for name in CONTENT_FIELDS}
    content = frozen_meal_content(content, snapshot.fact_snapshot)
    if content["days"]:
        confirm_recommended_stays(session, trip, content["days"])
    if trip.lodging_revision != snapshot.lodging_revision:
        content["day"] = content["days"][0]
        content["lodging_revision"] = trip.lodging_revision
    version = ItineraryVersion(
        trip_id=trip.trip_id, version_no=previous.version_no + 1 if previous else 1,
        source_candidate_id=candidate.candidate_id, input_snapshot_id=snapshot.input_snapshot_id,
        previous_version_id=trip.current_itinerary_version_id,
        content=content, fact_refs=deepcopy(refs),
        engine_version=candidate.engine_version, policy_version=candidate.policy_version, contract_version=candidate.contract_version,
    )
    session.add(version)
    session.flush()
    trip.current_itinerary_version_id = version.itinerary_version_id
    if trip.lifecycle == "draft":
        trip.lifecycle = "confirmed"
    candidate.status = "confirmed"
    session.execute(update(CandidatePlan).where(
        CandidatePlan.trip_id == trip.trip_id, CandidatePlan.candidate_id != candidate.candidate_id,
        CandidatePlan.status.in_(("draft", "confirmable")),
    ).values(status="superseded"))
    receipt = ConfirmationReceipt(
        trip_id=trip.trip_id, idempotency_key=body.idempotency_key, candidate_id=candidate.candidate_id,
        itinerary_version_id=version.itinerary_version_id, request_fingerprint=fingerprint(body),
    )
    session.add(receipt)
    session.flush()
    invalidate_stale_jobs(session, trip.trip_id, "base_version_changed")
    return ConfirmationView(receipt=receipt, itinerary_version=version)


def stale_open_start(dates, document, lifecycle, now):
    """出发前按“从首个景点开始”、没有当前位置重排的首日方案：首日已经过去，或已出发、已过出发时刻，就不能再确认，要按当前位置重排。"""
    first = (value(document, "dates") or {}).get("start_date")
    if document.get("start_point", {}).get("state") != "unlimited" or first not in dates:
        return False
    today = str(now.date())
    return first < today or (first == today and not open_start_before_departure(document, lifecycle, now))


def confirm(session: Session, trip_id: UUID, owner: str, body: ConfirmItinerary, *,
            now: datetime | None = None) -> tuple[ConfirmationView, bool]:
    lifecycle = session.scalar(select(Trip.lifecycle).where(Trip.trip_id == trip_id, Trip.owner_ref == owner))
    if lifecycle is None:
        raise ItineraryError(404, "candidate_not_found")
    prior = existing_receipt(session, trip_id, body)
    if prior is not None:
        return prior, False
    try:
        if lifecycle == "finished":
            raise ItineraryError(409, "trip_finished")
        candidate, snapshot, refs = precheck(session, trip_id, owner, body)
    except ItineraryError:
        # Another identical request may have committed between the receipt lookup and precheck.
        prior = existing_receipt(session, trip_id, body)
        if prior is not None:
            return prior, False
        raise
    # End the read transaction before acquiring the shared input-writer lock.
    session.commit()
    with transaction(session):
        trip = get_trip(session, trip_id, owner, lock=True)
        prior = existing_receipt(session, trip_id, body)
        if prior is not None:
            return prior, False
        if trip.lifecycle == "finished":
            raise ItineraryError(409, "trip_finished")
        check_versions(trip, snapshot, body)
        session.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": PUBLICATION_LOCK})
        check_freshness(session, refs, snapshot.fact_snapshot, candidate)
        session.refresh(candidate)
        check_status(candidate)
        local_now = (now or current_time()).astimezone(ZoneInfo("Asia/Shanghai"))
        if not snapshot.replan_scope:
            if all(date.fromisoformat(day["date"]) < local_now.date() for day in candidate.days or [candidate.day]):
                raise ItineraryError(409, "candidate_dates_passed")
        elif not snapshot.replan_scope.get("anchor") and stale_open_start(
                snapshot.replan_scope.get("dates", []), current_document(session, trip), trip.lifecycle, local_now):
            raise ItineraryError(409, "replan_departed")
        check_opening_selection(session, snapshot.fact_snapshot, candidate)
        return publish(session, trip, candidate, snapshot, refs, body), True
