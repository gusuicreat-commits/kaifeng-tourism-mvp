from datetime import UTC, datetime

from sqlalchemy import select, text

from bianliang.content import models as m
from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set
from bianliang.content.maintenance.models import ContentChange, ContentChangeSet
from bianliang.content.maintenance.records import MODELS, PUBLICATION_LOCK, canonical, get_record, identity, snapshot, values_for_write
from bianliang.content.maintenance.validation import Validation, validate


def get_change_set(session, change_set_id, *, lock=False):
    query = select(ContentChangeSet).where(ContentChangeSet.change_set_id == change_set_id)
    if lock:
        query = query.with_for_update()
    record = session.scalar(query.execution_options(populate_existing=True))
    if record is None:
        raise MaintenanceError(404, "change_set_not_found")
    return record


def changes_for(session, change_set_id):
    return list(session.scalars(select(ContentChange).where(ContentChange.change_set_id == change_set_id)
                               .order_by(ContentChange.created_at, ContentChange.change_id)))


def set_view(session, change_set, *, detail=True):
    result = {column.key: getattr(change_set, column.key) for column in change_set.__table__.columns}
    if not detail:
        return result
    changes = []
    for change in changes_for(session, change_set.change_set_id):
        history = session.scalar(select(m.ContentRevision).where(
            m.ContentRevision.change_set_id == change_set.change_set_id,
            m.ContentRevision.object_type == change.object_type, m.ContentRevision.object_id == change.object_id,
        ))
        row = get_record(session, change.object_type, change.object_id)
        before = history.before_snapshot if history else snapshot(row) if row is not None else None
        after = history.snapshot if history else change.payload
        if change.operation == "withdraw" and not history:
            after = {**(before or {}), **change.payload, "publish_status": "withdrawn"}
        diff = {field: {"before": (before or {}).get(field), "after": after.get(field)}
                for field in sorted(set(before or {}) | set(after)) if (before or {}).get(field) != after.get(field)}
        changes.append({column.key: getattr(change, column.key) for column in change.__table__.columns} | {"diff": diff})
    return {**result, "changes": changes,
            "errors": [{"change_id": row["change_id"], **error} for row in changes for error in row["validation"].get("errors", [])],
            "warnings": [{"change_id": row["change_id"], **warning} for row in changes for warning in row["validation"].get("warnings", [])]}


def validate_change_set(session, change_set_id):
    change_set = get_change_set(session, change_set_id, lock=True)
    if change_set.status not in ("draft", "validated"):
        raise MaintenanceError(409, "change_set_not_editable")
    validate(session, change_set, changes_for(session, change_set_id))
    return change_set


def record_revision(session, row, kind, before, change_set_id):
    after = snapshot(row)
    object_id = identity(kind, after)
    session.add(m.ContentRevision(object_type=kind, object_id=object_id, revision=row.revision,
                                  before_snapshot=before, snapshot=after, origin="maintenance", change_set_id=change_set_id))
    return {"object_type": kind, "object_id": object_id, "revision": row.revision, "before": before, "after": after}


def check_revisions(session, changes):
    conflicts = []
    for change in sorted(changes, key=lambda row: (row.object_type, row.object_id)):
        current = get_record(session, change.object_type, change.object_id, lock=True)
        if ((change.operation == "create" and current is not None)
                or (change.operation != "create" and (current is None or current.revision != change.base_revision))):
            conflicts.append({"object_type": change.object_type, "object_id": change.object_id,
                              "base_revision": change.base_revision, "current_revision": current.revision if current is not None else None})
    if conflicts:
        raise MaintenanceError(409, "revision_conflict", objects=conflicts)


def apply_change(session, change, payload, change_set_id):
    kind = change.object_type
    row = get_record(session, kind, change.object_id)
    before = snapshot(row) if row is not None else None
    if change.operation == "withdraw":
        row.publish_status = "withdrawn"
        if kind == "place" and payload.get("superseded_by"):
            row.superseded_by = payload["superseded_by"]
    else:
        values = values_for_write(kind, payload)
        if row is None:
            if kind == "fact_evidence":
                session.execute(text("SELECT setval(pg_get_serial_sequence('fact_evidence', 'evidence_id'), "
                                     "greatest(nextval(pg_get_serial_sequence('fact_evidence', 'evidence_id')), :evidence_id))"),
                                {"evidence_id": values["evidence_id"]})
            row = MODELS[kind](**values)
            session.add(row)
        else:
            for field, value in values.items():
                setattr(row, field, value)
        row.publish_status = "published"
    row.revision = before["revision"] + 1 if before else 1
    session.flush()
    return row, record_revision(session, row, kind, before, change_set_id)


def attach_sources(session, kind, object_id, source_ids, change_set_id):
    published = []
    for source_id in sorted(set(source_ids)):
        evidence = next((row for row in session.scalars(select(m.FactEvidence).where(
            m.FactEvidence.object_id == object_id, m.FactEvidence.source_id == source_id,
            m.FactEvidence.field.is_(None),
        )) if canonical(row.object_type) == kind), None)
        if evidence is not None and evidence.publish_status == "published":
            continue
        before = snapshot(evidence) if evidence is not None else None
        if evidence is None:
            evidence = m.FactEvidence(object_type=kind, object_id=object_id, source_id=source_id)
            session.add(evidence)
        evidence.publish_status = "published"
        evidence.revision = before["revision"] + 1 if before else 1
        session.flush()
        published.append(record_revision(session, evidence, "fact_evidence", before, change_set_id))
    return published


def synchronize_catalog(session, row, kind, operation, change_set_id):
    if kind not in ("place", "program", "food", "vendor"):
        return []
    object_id = identity(kind, snapshot(row))
    items = list(session.scalars(select(m.CatalogItem).where(getattr(m.CatalogItem, kind + "_id") == object_id)))
    if operation == "withdraw":
        published = []
        for item in items:
            if item.publish_status == "withdrawn":
                continue
            before = snapshot(item)
            item.publish_status, item.revision = "withdrawn", item.revision + 1
            session.flush()
            published.append(record_revision(session, item, "catalog_item", before, change_set_id))
        return published
    if items or (kind == "place" and row.place_type not in ("scenic", "night_visit")):
        return []
    place = session.get(m.Place, row.place_id) if kind == "vendor" and row.place_id else None
    title = getattr(row, "name", None) or (place.name if place else object_id)
    item = m.CatalogItem(item_id=f"{kind}:{object_id}", item_type=kind, title=title,
                         **{kind + "_id": object_id}, revision=1)
    session.add(item)
    session.flush()
    return [record_revision(session, item, "catalog_item", None, change_set_id)]


def publish(session, change_set_id):
    # Serialize maintenance publishers so cross-object validation sees one committed catalog.
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PUBLICATION_LOCK})
    change_set = get_change_set(session, change_set_id, lock=True)
    if change_set.status != "validated":
        raise MaintenanceError(409, "change_set_not_validated")
    changes = changes_for(session, change_set_id)
    check_revisions(session, changes)
    validator = Validation(session, change_set, changes)
    parsed = validator.run()
    if change_set.status != "validated":
        raise MaintenanceError(409, "publication_validation_failed", errors=[
            {"change_id": str(change.change_id), **error} for change in changes for error in change.validation["errors"]])
    pending, published, applied = list(changes), [], []
    while pending:
        ready = [change for change in pending if all(
            object_id is None or (target == change.object_type and str(object_id) == change.object_id)
            or get_record(session, target, str(object_id)) is not None
            for target, object_id, _ in validator.related(change.object_type, parsed[change.change_id]))]
        if not ready:
            raise MaintenanceError(409, "cyclic_change_dependencies")
        for change in ready:
            row, event = apply_change(session, change, parsed[change.change_id], change_set_id)
            applied.append((change, row))
            published.append(event)
            pending.remove(change)
    for change, row in applied:
        if change.operation != "withdraw" and change.object_type not in ("source", "fact_evidence"):
            published.extend(attach_sources(session, change.object_type, change.object_id,
                                            parsed[change.change_id].get("source_ids", []), change_set_id))
    for change, row in applied:
        published.extend(synchronize_catalog(session, row, change.object_type, change.operation, change_set_id))
    change_set.status, change_set.published_at = "published", datetime.now(UTC)
    session.flush()
    return change_set, published


def merge(session, keep, retire, note):
    kept = session.get(m.CatalogItem, keep)
    if kept is None or kept.publish_status != "published":
        raise MaintenanceError(404, "catalog_item_not_found")
    if not retire or keep in retire or len(set(retire)) != len(retire):
        raise MaintenanceError(422, "invalid_merge_selection")
    records, seen = [], set()
    kept_id = getattr(kept, kept.item_type + "_id")
    for item_id in retire:
        item = session.get(m.CatalogItem, item_id)
        if item is None or item.publish_status != "published":
            raise MaintenanceError(404, "catalog_item_not_found")
        if item.item_type != kept.item_type:
            raise MaintenanceError(422, "merge_type_mismatch")
        object_id = getattr(item, item.item_type + "_id")
        if object_id == kept_id:
            raise MaintenanceError(422, "merge_target_is_keep")
        row = get_record(session, item.item_type, object_id)
        if (item.item_type, object_id) not in seen:
            payload = {"superseded_by": kept_id} if item.item_type == "place" else {}
            records.append((item.item_type, {"object_id": object_id, "operation": "withdraw",
                                           "base_revision": row.revision, "payload": payload}))
            seen.add((item.item_type, object_id))
        records.append(("catalog_item", {"object_id": item_id, "operation": "withdraw",
                                         "base_revision": item.revision, "payload": {}}))
    return create_change_set(session, records, title=f"Merge into {keep}", source_note=note)
