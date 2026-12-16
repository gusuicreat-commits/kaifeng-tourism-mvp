from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bianliang.content.models import CatalogItem
from bianliang.workspace import schemas
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import BasketItem, FactGap, InterestSnapshot, Trip

GROUPS = ("play", "eat")
PRIORITY_LABELS = {
    "play": {"must": "必去", "want": "想去", "backup": "候补"},
    "eat": {"must": "必吃", "want": "想吃", "backup": "候补"},
}
ITEM_GROUPS = {"place": "play", "program": "play", "food": "eat", "vendor": "eat"}


def create_trip(session: Session, owner_ref: str, city: str) -> Trip:
    trip = Trip(owner_ref=owner_ref, city=city)
    session.add(trip)
    session.flush()
    return trip


def get_trip(session: Session, trip_id: UUID, owner_ref: str, *, lock: bool = False) -> Trip:
    statement = select(Trip).where(Trip.trip_id == trip_id, Trip.owner_ref == owner_ref)
    if lock:
        statement = statement.with_for_update()
    trip = session.scalar(statement.execution_options(populate_existing=True))
    if trip is None:
        raise WorkspaceError(404, "trip_not_found")
    return trip


def _check_revision(trip: Trip, expected_revision: int) -> None:
    if trip.basket_revision != expected_revision:
        raise WorkspaceError(409, "revision_conflict", current_revision=trip.basket_revision)


def active_item(session: Session, trip_id: UUID, item_id: str) -> BasketItem | None:
    return session.scalar(select(BasketItem).where(
        BasketItem.trip_id == trip_id, BasketItem.item_id == item_id, BasketItem.removed_at.is_(None),
    ))


def _active_items(session: Session, trip_id: UUID):
    return session.execute(
        select(BasketItem, CatalogItem).join(CatalogItem, BasketItem.item_id == CatalogItem.item_id)
        .where(BasketItem.trip_id == trip_id, BasketItem.removed_at.is_(None))
        .order_by(BasketItem.rank.asc().nullslast(), BasketItem.added_revision)
    ).all()


def put_item(session: Session, trip_id: UUID, owner_ref: str, item_id: str, body: schemas.BasketItemWrite, *, source="user") -> Trip:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    _check_revision(trip, body.expected_revision)
    item = active_item(session, trip_id, item_id)
    changes = body.model_dump(exclude_unset=True, exclude={"expected_revision", "from_note"})
    if body.from_note:
        _check_note_timing(session, trip, item, changes)
    expression = changes.get("expression", {})
    if not expression.get("timing"):
        expression.pop("quote_turn", None)
    next_revision = trip.basket_revision + 1
    if item is None:
        catalog = session.scalar(select(CatalogItem).where(
            CatalogItem.item_id == item_id, CatalogItem.publish_status == "published",
        ))
        if catalog is None:
            raise WorkspaceError(422, "catalog_item_unavailable")
        item = BasketItem(
            trip_id=trip_id, item_id=item_id, interest_group=ITEM_GROUPS[catalog.item_type],
            priority=body.priority, rank=body.rank, note=body.note, expression=expression, source=source,
            added_revision=next_revision, updated_revision=next_revision,
        )
        session.add(item)
    else:
        if "priority" in changes and changes["priority"] != item.priority and "rank" not in changes:
            changes["rank"] = None
        if all(getattr(item, key) == value for key, value in changes.items()):
            return trip
        for key, value in changes.items():
            setattr(item, key, value)
        item.updated_revision = next_revision
    trip.basket_revision = next_revision
    session.flush()
    return trip


def _check_note_timing(session, trip, item, changes):
    from bianliang.requirements.service import current_document, dates_value
    from bianliang.workflow.interest_timing import note_timing

    expression = changes.get("expression") or {}
    suggestion = note_timing(item.note, dates_value(current_document(session, trip))) if item and not item.expression.get("timing") else None
    if set(changes) != {"expression"} or suggestion is None or expression != {
            **item.expression, "timing": suggestion["timing"], "timing_quote": suggestion["quote"]}:
        raise WorkspaceError(409, "note_timing_changed")


def remove_item(session: Session, trip_id: UUID, owner_ref: str, item_id: str, expected_revision: int) -> Trip:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    _check_revision(trip, expected_revision)
    item = active_item(session, trip_id, item_id)
    if item is None:
        raise WorkspaceError(404, "basket_item_not_found")
    trip.basket_revision += 1
    item.removed_at = datetime.now(UTC)
    item.removed_revision = item.updated_revision = trip.basket_revision
    session.flush()
    return trip


def confirm_interests(session: Session, trip_id: UUID, owner_ref: str, expected_revision: int, *,
                      formal_adjustment=False) -> tuple[InterestSnapshot, Trip]:
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    _check_revision(trip, expected_revision)
    previous = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    snapshot = session.scalar(select(InterestSnapshot).where(
        InterestSnapshot.trip_id == trip_id, InterestSnapshot.basket_revision == trip.basket_revision,
        InterestSnapshot.is_partial.is_(False),
    ))
    if snapshot is None:
        entries = [
            {"item_id": item.item_id, "item_type": catalog.item_type, "interest_group": item.interest_group,
             "priority": item.priority, "rank": item.rank, "title": catalog.title, "expression": deepcopy(item.expression)}
            for item, catalog in _active_items(session, trip_id)
        ]
        participating = [group for group in GROUPS if any(
            entry["interest_group"] == group and entry["priority"] in ("must", "want") for entry in entries
        )]
        if not participating and not formal_adjustment:
            raise WorkspaceError(422, "no_participating_interests")
        snapshot = InterestSnapshot(
            trip_id=trip_id, basket_revision=trip.basket_revision, entries=entries, participating_groups=participating,
        )
        session.add(snapshot)
        session.flush()
    trip.current_interest_snapshot_id = snapshot.snapshot_id
    session.flush()
    if previous != snapshot:
        from bianliang.planning.input_adjustments import queue_adjustment

        queue_adjustment(session, trip, interests_before=previous, defer=formal_adjustment)
    return snapshot, trip


def get_snapshot(session: Session, trip_id: UUID, owner_ref: str, snapshot_id: UUID) -> InterestSnapshot:
    get_trip(session, trip_id, owner_ref)
    snapshot = session.scalar(select(InterestSnapshot).where(
        InterestSnapshot.snapshot_id == snapshot_id, InterestSnapshot.trip_id == trip_id,
    ))
    if snapshot is None:
        raise WorkspaceError(404, "snapshot_not_found")
    return snapshot


def trip_view(session: Session, trip: Trip) -> schemas.TripView:
    from bianliang.workspace.lodging import choices, commitments, columns
    from bianliang.jobs.service import can_preview_adjustment, latest_job_view
    from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
    from bianliang.jobs.state import ACTIVE
    from bianliang.requirements.service import current_document, dates_value, requirement_summary
    from bianliang.workflow.interest_timing import note_timing
    from bianliang.workspace.fact_gaps import facts_resume

    basket = {group: {priority: [] for priority in ("must", "want", "backup")} for group in GROUPS}
    span = dates_value(current_document(session, trip))
    for item, catalog in _active_items(session, trip.trip_id):
        # 备注里写了时段、日期而这一项还没有时段偏好时，带上识别结果，由游客点一下确认后才写进偏好。
        suggestion = note_timing(item.note, span) if item.note and not item.expression.get("timing") else None
        basket[item.interest_group][item.priority].append({
            "source": item.source,
            "item_id": item.item_id, "item_type": catalog.item_type, "title": catalog.title,
            "priority": item.priority, "priority_label": PRIORITY_LABELS[item.interest_group][item.priority],
            "rank": item.rank, "note": item.note, "expression": item.expression,
            "added_revision": item.added_revision, "updated_revision": item.updated_revision,
            "note_timing": suggestion,
        })
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    open_gaps = session.scalar(select(func.count()).select_from(FactGap).where(
        FactGap.trip_id == trip.trip_id, FactGap.status == "open",
    ))
    latest_job = latest_job_view(session, trip)
    latest_adjustment = None
    if latest_job and latest_job["status"] in ACTIVE | {"succeeded"}:
        job = session.get(PlanningJob, latest_job["job_id"])
        if job.kind in ("replan", "alternative", "resume_after_facts") and job.scope.get("dates"):
            snapshot_inputs = session.get(PlanningInputSnapshot, job.input_snapshot_id)
            if latest_job["is_current_input"] or can_preview_adjustment(job, snapshot_inputs, trip):
                latest_adjustment = latest_job
    return schemas.TripView(
        trip_id=trip.trip_id, city=trip.city, lifecycle=trip.lifecycle, basket_revision=trip.basket_revision,
        needs_interest_confirmation=needs_interest_confirmation(trip, snapshot),
        requirements=requirement_summary(session, trip).model_dump(), expense_revision=trip.expense_revision,
        progress_version=trip.progress_version,
        lodging_revision=trip.lodging_revision, overnights=[columns(row) for row in choices(session, trip.trip_id)],
        commitments=[columns(row) for row in commitments(session, trip.trip_id)],
        basket=basket, current_interest_snapshot=snapshot, open_fact_gaps=open_gaps,
        current_itinerary_version_id=trip.current_itinerary_version_id,
        latest_job=latest_job,
        latest_adjustment=latest_adjustment,
        facts_resume=facts_resume(session, trip.trip_id),
    )


def needs_interest_confirmation(trip: Trip, snapshot: InterestSnapshot | None) -> bool:
    return snapshot is None or snapshot.is_partial or snapshot.basket_revision != trip.basket_revision


def adopt_interest_differences(session: Session, trip: Trip, owner: str, differences: list[dict], *, defer_adjustment=False) -> InterestSnapshot:
    previous = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    entries = {entry["item_id"]: deepcopy(entry) for entry in previous.entries} if previous else {}
    changed_ids = {diff["item_id"] for diff in differences}
    untouched_edits = previous is not None and (previous.is_partial or any(
        item.item_id not in changed_ids and item.updated_revision > previous.basket_revision
        for item, _ in _active_items(session, trip.trip_id)))
    for diff in differences:
        identity = diff["item_id"]
        if diff["action"] == "remove":
            active = active_item(session, trip.trip_id, identity)
            if active is not None:
                remove_item(session, trip.trip_id, owner, identity, trip.basket_revision)
            entries.pop(identity, None)
            continue
        put_item(session, trip.trip_id, owner, identity, schemas.BasketItemWrite(
            expected_revision=trip.basket_revision, priority=diff["priority"], rank=diff.get("rank"),
            expression=diff["expression"],
        ))
        catalog = session.get(CatalogItem, identity)
        entries[identity] = {"item_id": identity, "item_type": catalog.item_type,
                             "interest_group": ITEM_GROUPS[catalog.item_type], "title": catalog.title,
                             "priority": diff["priority"], "rank": diff.get("rank"), "expression": diff["expression"]}
    groups = [group for group in GROUPS if any(entry["interest_group"] == group and entry["priority"] != "backup"
                                               for entry in entries.values())]
    # Proposals can remove the final target; an empty confirmed snapshot still cannot start planning.
    active = {item.item_id: (item.priority, item.rank, item.expression) for item, _ in _active_items(session, trip.trip_id)}
    accepted = {key: (entry["priority"], entry["rank"], entry["expression"]) for key, entry in entries.items()}
    partial = active != accepted or untouched_edits
    if previous and previous.entries == list(entries.values()) and previous.basket_revision == trip.basket_revision:
        return previous
    snapshot = InterestSnapshot(trip_id=trip.trip_id, basket_revision=trip.basket_revision,
                                is_partial=partial, entries=list(entries.values()), participating_groups=groups)
    session.add(snapshot)
    session.flush()
    trip.current_interest_snapshot_id = snapshot.snapshot_id
    session.flush()
    from bianliang.planning.input_adjustments import queue_adjustment

    queue_adjustment(session, trip, interests_before=previous, defer=defer_adjustment)
    return snapshot
