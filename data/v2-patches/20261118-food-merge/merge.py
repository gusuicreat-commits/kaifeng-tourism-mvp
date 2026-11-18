import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
import sys

from sqlalchemy import create_engine, func, or_, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "server"))

from bianliang.content import models as catalog
from bianliang.content.maintenance import service
from bianliang.content.maintenance.models import ContentChange, ContentChangeSet
from bianliang.content.maintenance.records import PUBLICATION_LOCK, snapshot
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.service import invalidate_stale_jobs
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip


GROUPS = {
    "food_wb_000001": ("food_guantangbao", "food_xiaolong_guantangbao"),
    "food_wb_000002": ("food_huanghe_liyu_beimian", "food_liyu_beimian"),
    "food_wb_000003": ("food_tongziji",),
    "food_wb_000004": ("food_chaoliangfen",),
    "food_wb_000005": ("food_xingrencha",),
    "food_wb_000007": ("food_yangrou_kangmo",),
    "food_wb_000008": ("food_guotie",),
    "food_wb_000009": ("food_sanhen_tang",),
}
MERGE_NOTE = "F8: 2026-11-18 approved equivalent dishes"
PRIORITY_ORDER = {"must": 0, "want": 1, "backup": 2}


def published_supplies(session, food_ids):
    return list(session.scalars(select(catalog.FoodSupply).where(
        catalog.FoodSupply.food_id.in_(food_ids), catalog.FoodSupply.publish_status == "published",
    ).order_by(catalog.FoodSupply.supply_id)))


def add_change(session, change_set, kind, identity, payload, revision=None):
    session.add(ContentChange(change_set_id=change_set.change_set_id, object_type=kind,
                              object_id=identity, operation="update" if revision else "create",
                              base_revision=revision, payload=payload))


def carry_sources(session, change_set, keep_id, retire_ids):
    rows = list(session.scalars(select(catalog.FactEvidence).where(
        catalog.FactEvidence.object_type == "food", catalog.FactEvidence.object_id.in_([keep_id, *retire_ids]),
    ).order_by(catalog.FactEvidence.evidence_id)))
    kept = {(row.source_id, row.field or ""): row for row in rows if row.object_id == keep_id}
    changes = {}
    for row in rows:
        if row.object_id == keep_id or row.publish_status != "published":
            continue
        key = (row.source_id, row.field or "")
        previous = kept.get(key)
        if key not in changes:
            if previous and previous.publish_status != "published":
                raise ValueError(f"Source evidence was previously withdrawn on {keep_id}: {row.source_id}")
            evidence_id = previous.evidence_id if previous else session.scalar(text(
                "SELECT nextval(pg_get_serial_sequence('fact_evidence', 'evidence_id'))"))
            payload = {**snapshot(previous or row), "evidence_id": evidence_id, "object_id": keep_id}
            changes[key] = (payload, previous)
        payload, _ = changes[key]
        notes = (payload["note"] or "").splitlines() + (row.note or "").splitlines()
        payload["note"] = "\n".join(dict.fromkeys(notes)) or None
    for payload, previous in changes.values():
        if previous and payload["note"] == previous.note:
            continue
        add_change(session, change_set, "fact_evidence", str(payload["evidence_id"]), payload,
                   previous.revision if previous else None)


def already_merged(session, item_id, keep_item_id):
    return session.scalar(select(ContentChange.change_id).join(ContentChangeSet).where(
        ContentChangeSet.title == f"Merge into {keep_item_id}", ContentChangeSet.source_note == MERGE_NOTE,
        ContentChangeSet.status == "published", ContentChange.object_type == "catalog_item",
        ContentChange.operation == "withdraw", ContentChange.object_id == item_id,
    ).limit(1)) is not None


def merge_group(session, keep_id, retire_ids):
    keep_item_id = f"food:{keep_id}"
    retired = [session.get(catalog.Food, identity) for identity in retire_ids]
    keep = session.get(catalog.Food, keep_id)
    if keep is None or keep.publish_status != "published" or any(row is None for row in retired):
        raise ValueError(f"Missing approved food records for {keep_id}")
    active = []
    for row in retired:
        if row.publish_status == "published":
            active.append(row)
        elif row.publish_status != "withdrawn" or not already_merged(session, f"food:{row.food_id}", keep_item_id):
            raise ValueError(f"Unexpected publication state for {row.food_id}")
    supplies = published_supplies(session, [keep_id, *(row.food_id for row in active)])
    before = {identity: len({supply.vendor_id for supply in supplies if supply.food_id == identity})
              for identity in (keep_id, *retire_ids)}
    result = {"keep": keep_id, "before": before, "after": before[keep_id], "merged": [],
              "aliases_before": len(keep.aliases), "aliases_after": len(keep.aliases)}
    if not active:
        return result
    active_ids = [row.food_id for row in active]
    change_set = service.merge(session, keep_item_id, [f"food:{identity}" for identity in active_ids], MERGE_NOTE)
    aliases = list(dict.fromkeys([*keep.aliases, *(alias for row in active for alias in (row.name, *row.aliases)
                                                   if alias and alias != keep.name)]))
    add_change(session, change_set, "food", keep_id, {**snapshot(keep), "aliases": aliases}, keep.revision)
    carry_sources(session, change_set, keep_id, active_ids)
    for supply in supplies:
        if supply.food_id != keep_id:
            add_change(session, change_set, "food_supply", supply.supply_id,
                       {**snapshot(supply), "food_id": keep_id}, supply.revision)
    session.flush()
    service.validate_change_set(session, change_set.change_set_id)
    if change_set.status != "validated":
        raise ValueError(f"Merge validation failed for {keep_id}: {service.set_view(session, change_set)['errors']}")
    service.publish(session, change_set.change_set_id)
    after = len({row.vendor_id for row in published_supplies(session, [keep_id])})
    if after != len({row.vendor_id for row in supplies}):
        raise ValueError(f"Unexpected vendor count after merging {keep_id}")
    return {**result, "after": after, "aliases_after": len(keep.aliases), "merged": active_ids}


def priority_key(priority, rank):
    return PRIORITY_ORDER[priority], rank if rank is not None else float("inf")


def migrate_basket(session, trip, replacements):
    rows = list(session.scalars(select(BasketItem).where(BasketItem.trip_id == trip.trip_id,
                                                        BasketItem.removed_at.is_(None))))
    changed = [row for row in rows if row.item_id in replacements]
    if not changed:
        return 0
    trip.basket_revision += 1
    for kept_id in sorted({replacements[row.item_id] for row in changed}):
        group = [row for row in rows if replacements.get(row.item_id, row.item_id) == kept_id]
        group.sort(key=lambda row: (*priority_key(row.priority, row.rank), row.item_id != kept_id, row.item_id))
        winner = group[0]
        kept = next((row for row in group if row.item_id == kept_id), winner)
        kept.item_id, kept.priority, kept.rank = kept_id, winner.priority, winner.rank
        kept.updated_revision = trip.basket_revision
        kept.note = "\n".join(dict.fromkeys(row.note for row in group if row.note)) or None
        kept.expression = {key: value for row in reversed(group) for key, value in row.expression.items()}
        for row in group:
            if row is not kept:
                row.removed_at = datetime.now(UTC)
                row.removed_revision = row.updated_revision = trip.basket_revision
    session.flush()
    return len(changed)


def migrate_interest(session, trip, previous, replacements, old_revision):
    if previous is None or not any(entry["item_id"] in replacements for entry in previous.entries):
        return False
    entries = {}
    for entry in sorted(previous.entries, key=lambda entry: (
        *priority_key(entry["priority"], entry["rank"]), entry["item_id"] in replacements,
    )):
        kept_id = replacements.get(entry["item_id"], entry["item_id"])
        if kept_id not in entries:
            title = session.get(catalog.CatalogItem, kept_id).title if kept_id != entry["item_id"] else entry["title"]
            entries[kept_id] = {**entry, "item_id": kept_id, "title": title}
        else:
            entries[kept_id]["expression"] = {**entry["expression"], **entries[kept_id]["expression"]}
    successor = InterestSnapshot(trip_id=trip.trip_id, basket_revision=trip.basket_revision,
                                 entries=list(entries.values()), participating_groups=previous.participating_groups,
                                 is_partial=previous.is_partial or previous.basket_revision != old_revision)
    session.add(successor)
    session.flush()
    trip.current_interest_snapshot_id = successor.snapshot_id
    session.flush()
    invalidate_stale_jobs(session, trip.trip_id, "inputs_changed")
    return True


def migrate_references(session, replacements):
    result = {"basket_items": 0, "interest_snapshots": 0, "invalidated_candidates": 0}
    if not replacements:
        return result
    snapshot_ids = select(InterestSnapshot.snapshot_id).where(or_(*(
        InterestSnapshot.entries.contains([{"item_id": item_id}]) for item_id in replacements)))
    basket_trips = select(BasketItem.trip_id).where(BasketItem.item_id.in_(replacements),
                                                   BasketItem.removed_at.is_(None))
    trips = list(session.scalars(select(Trip).where(or_(Trip.trip_id.in_(basket_trips),
        Trip.current_interest_snapshot_id.in_(snapshot_ids))).order_by(Trip.trip_id).with_for_update()))
    for trip in trips:
        previous = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
        old_revision = trip.basket_revision
        result["basket_items"] += migrate_basket(session, trip, replacements)
        result["interest_snapshots"] += migrate_interest(session, trip, previous, replacements, old_revision)
    affected_inputs = select(PlanningInputSnapshot.input_snapshot_id).where(
        PlanningInputSnapshot.interest_snapshot_id.in_(snapshot_ids))
    result["invalidated_candidates"] = session.execute(update(CandidatePlan).where(
        CandidatePlan.input_snapshot_id.in_(affected_inputs), CandidatePlan.status.in_(("draft", "confirmable")),
    ).values(status="invalidated")).rowcount
    return result


def run(session, groups=GROUPS):
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PUBLICATION_LOCK})
    results = [merge_group(session, keep, retire) for keep, retire in groups.items()]
    replacements = {f"food:{old}": f"food:{result['keep']}" for result in results for old in result["merged"]}
    return {"groups": results, "references": migrate_references(session, replacements)}


def main():
    parser = argparse.ArgumentParser(description="Publish the approved F8 food merges")
    parser.add_argument("database_url")
    args = parser.parse_args()
    url = make_url(args.database_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if url.host != "127.0.0.1" or url.port != 5433 or not url.database or url.database == "bianliang_dev":
        parser.error("Use an explicit local PostgreSQL database on 127.0.0.1:5433 other than bianliang_dev")
    engine = create_engine(url, connect_args={"options": "-c timezone=Asia/Shanghai"})
    try:
        with Session(engine) as session, session.begin():
            result = run(session)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
