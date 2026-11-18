import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import runpy
import sys
from urllib.parse import urlsplit

from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

PATCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PATCH_DIR.parents[2] / "server"))

from bianliang.content import models as catalog
from bianliang.content.maintenance import service
from bianliang.content.maintenance.models import ContentChange
from bianliang.content.maintenance.records import PUBLICATION_LOCK, snapshot
from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.models import BasketItem, InterestSnapshot


QINGMING = "pl_wb_000001"
WANSHUI = "pl_wb_000002"
MERGE_NOTE = "D5 2026-11-18: merge legacy orphan programs by normalized name and attribution evidence"
INTRO_FIELDS = ("description", "notes", "stage_name", "schedule_text")
NAME_PUNCTUATION = re.compile(r"[《》（）()·•\s]")
SOURCE_PARKS = {"qmsyun.com": QINGMING, "dasongwuxiacheng.com": WANSHUI}
MAPPED_STAGES = {
    "program_qm_002": "迎宾门外广场",
    "program_qm_005": "端门内广场",
    "program_qm_039": "勾栏瓦肆",
    "program_qm_041": "勾栏瓦肆",
    "program_qm_051": "勾栏瓦肆",
    "program_qm_083": "音乐广场",
    "program_qm_085": "四方院",
    "program_qm_104": "四方院",
    "program_qm_137": "四方院",
}


def normalized(value):
    return NAME_PUNCTUATION.sub("", value)


def references_id(value, identifiers):
    if isinstance(value, dict):
        return not identifiers.isdisjoint(value) or references_id(list(value.values()), identifiers)
    if isinstance(value, list):
        return any(references_id(element, identifiers) for element in value)
    return isinstance(value, str) and value in identifiers


def matching_json_ids(session, statement, identifiers):
    if not identifiers:
        return set()
    return {row[0] for row in session.execute(statement)
            if any(references_id(value, identifiers) for value in row[1:])}


def reference_counts(session, program_ids, item_ids):
    identifiers = set(program_ids) | set(item_ids)
    baskets, basket_items = session.execute(select(
        func.count(func.distinct(BasketItem.trip_id)), func.count(),
    ).where(BasketItem.item_id.in_(item_ids))).one()
    interests = matching_json_ids(session, select(InterestSnapshot.snapshot_id, InterestSnapshot.entries), identifiers)
    inputs = matching_json_ids(session, select(
        PlanningInputSnapshot.input_snapshot_id, PlanningInputSnapshot.fact_snapshot,
    ), identifiers)
    inputs.update(session.scalars(select(PlanningInputSnapshot.input_snapshot_id).where(
        PlanningInputSnapshot.interest_snapshot_id.in_(interests),
    )))
    candidates = matching_json_ids(session, select(
        CandidatePlan.candidate_id, CandidatePlan.day, CandidatePlan.days, CandidatePlan.interest_outcomes,
        CandidatePlan.coverage, CandidatePlan.meals, CandidatePlan.costs, CandidatePlan.assumptions,
        CandidatePlan.review, CandidatePlan.diff,
    ), identifiers)
    candidates.update(session.scalars(select(CandidatePlan.candidate_id).where(CandidatePlan.input_snapshot_id.in_(inputs))))
    itineraries = matching_json_ids(session, select(
        ItineraryVersion.itinerary_version_id, ItineraryVersion.content, ItineraryVersion.fact_refs,
    ), identifiers)
    itineraries.update(session.scalars(select(ItineraryVersion.itinerary_version_id).where(
        ItineraryVersion.source_candidate_id.in_(candidates) | ItineraryVersion.input_snapshot_id.in_(inputs),
    )))
    return {"baskets": baskets, "basket_items": basket_items, "interest_snapshots": len(interests),
            "candidates": len(candidates), "itinerary_versions": len(itineraries)}, candidates


def published_evidence(session):
    evidence, parks = defaultdict(list), defaultdict(set)
    rows = session.execute(select(catalog.FactEvidence, catalog.Source.url).join(catalog.Source).where(
        catalog.FactEvidence.object_type == "program", catalog.FactEvidence.publish_status == "published",
        catalog.Source.publish_status == "published",
    ).order_by(catalog.FactEvidence.evidence_id))
    for row, url in rows:
        evidence[row.object_id].append(row)
        if url:
            parsed = urlsplit(url)
            park = SOURCE_PARKS.get((parsed.hostname or "").removeprefix("www."))
            if parsed.scheme in ("http", "https") and park:
                parks[row.object_id].add(park)
    return evidence, parks


def program_stages(session, programs):
    stages = defaultdict(set)
    for program in programs:
        if program.stage_name and normalized(program.stage_name):
            stages[program.program_id].add(normalized(program.stage_name))
    for program_id, name in session.execute(select(catalog.ShowSession.program_id, catalog.Place.name)
            .join(catalog.Place, catalog.Place.place_id == catalog.ShowSession.stage_place_id)
            .where(catalog.ShowSession.publish_status == "published", catalog.Place.publish_status == "published").distinct()):
        if normalized(name):
            stages[program_id].add(normalized(name))
    return stages


def choose_target(orphan, candidates, source_parks, stages):
    orphan_stages = stages[orphan.program_id]
    mapped_stage = MAPPED_STAGES.get(orphan.program_id)
    if not orphan_stages and mapped_stage and source_parks == {QINGMING}:
        orphan_stages = {normalized(mapped_stage)}

    keep_park = QINGMING
    if any(candidate.place_id != QINGMING for candidate in candidates):
        if len(source_parks) != 1:
            return None, "park_not_established"
        keep_park = next(iter(source_parks))
    options = [candidate for candidate in candidates if candidate.place_id == keep_park]
    if orphan_stages:
        options = [candidate for candidate in options if not stages[candidate.program_id]
                   or not orphan_stages.isdisjoint(stages[candidate.program_id])]
    if len(options) > 1 and orphan.description and orphan.description.strip():
        same_description = [candidate for candidate in options if candidate.description
                            and candidate.description.strip() == orphan.description.strip()]
        if same_description:
            options = same_description
    if len(options) != 1:
        return None, "ambiguous_target" if len(options) > 1 else "no_matching_target"
    return options[0], None


def changed_fields(kept, orphan, old_items):
    old_names = [orphan.name, *orphan.aliases, *(item.title for item in old_items)]
    aliases = list(dict.fromkeys([*kept.aliases, *(name for name in old_names if name.strip() and name != kept.name)]))
    fields = {field: getattr(orphan, field) for field in INTRO_FIELDS
              if not (getattr(kept, field) or "").strip() and (getattr(orphan, field) or "").strip()}
    return fields, aliases


def add_change(session, change_set, kind, object_id, payload, revision=None):
    session.add(ContentChange(change_set_id=change_set.change_set_id, object_type=kind, object_id=object_id,
                              operation="update" if revision is not None else "create", base_revision=revision,
                              payload=payload))


def carry_evidence(session, change_set, kept_id, old_evidence):
    if not old_evidence:
        return
    existing = {(row.source_id, row.field or ""): row for row in session.scalars(select(catalog.FactEvidence).where(
        catalog.FactEvidence.object_type == "program", catalog.FactEvidence.object_id == kept_id,
    ))}
    for row in old_evidence:
        previous = existing.get((row.source_id, row.field or ""))
        if previous and previous.publish_status != "published":
            continue
        if previous:
            lines = (previous.note or "").splitlines() + (row.note or "").splitlines()
            note = "\n".join(dict.fromkeys(lines)) or None
            if note != previous.note:
                add_change(session, change_set, "fact_evidence", str(previous.evidence_id),
                           {**snapshot(previous), "note": note}, previous.revision)
            continue
        evidence_id = session.scalar(text("SELECT nextval(pg_get_serial_sequence('fact_evidence', 'evidence_id'))"))
        add_change(session, change_set, "fact_evidence", str(evidence_id),
                   {**snapshot(row), "evidence_id": evidence_id, "object_id": kept_id})


def merge_program(session, orphan, kept, old_items, keep_item, evidence):
    fields, aliases = changed_fields(kept, orphan, old_items)
    summaries = {item.summary for item in old_items if (item.summary or "").strip()}
    summary = next(iter(summaries)) if len(summaries) == 1 and not (keep_item.summary or "").strip() else None
    if (fields or summary is not None) and kept.validation_status == "verified" and orphan.validation_status != "verified":
        return "unverified_introduction"
    change_set = service.merge(session, keep_item.item_id, [item.item_id for item in old_items], MERGE_NOTE)
    if fields or aliases != kept.aliases:
        add_change(session, change_set, "program", kept.program_id,
                   {**snapshot(kept), **fields, "aliases": aliases}, kept.revision)
    if summary is not None:
        add_change(session, change_set, "catalog_item", keep_item.item_id,
                   {**snapshot(keep_item), "summary": summary}, keep_item.revision)
    carry_evidence(session, change_set, kept.program_id, evidence)
    session.flush()
    service.validate_change_set(session, change_set.change_set_id)
    if change_set.status != "validated":
        errors = service.set_view(session, change_set)["errors"]
        raise ValueError(f"Merge validation failed for {orphan.program_id}: {errors}")
    service.publish(session, change_set.change_set_id)
    return None


def collect_matches(session, published, orphans):
    by_name, items = defaultdict(list), defaultdict(list)
    for program in published:
        if program.place_id and normalized(program.name):
            by_name[normalized(program.name)].append(program)
    for item in session.scalars(select(catalog.CatalogItem).where(catalog.CatalogItem.item_type == "program")
                                .order_by(catalog.CatalogItem.item_id)):
        items[item.program_id].append(item)
    evidence, source_parks = published_evidence(session)
    stages = program_stages(session, published)
    orphan_ids = [orphan.program_id for orphan in orphans]
    with_sessions = set(session.scalars(select(catalog.ShowSession.program_id).where(
        catalog.ShowSession.program_id.in_(orphan_ids),
    )))
    pending, matches = [], []
    for orphan in orphans:
        candidates = by_name[normalized(orphan.name)]
        kept, reason = choose_target(orphan, candidates, source_parks[orphan.program_id], stages)
        old_items = [item for item in items[orphan.program_id] if item.publish_status == "published"]
        keep_items = [item for item in items[kept.program_id] if item.publish_status == "published"] if kept else []
        if orphan.program_id in with_sessions:
            reason = "has_show_sessions"
        if not reason and (not old_items or len(keep_items) != 1):
            reason = "ambiguous_or_missing_catalog_item"
        detail = {"program_id": orphan.program_id, "name": orphan.name,
                  "candidates": [candidate.program_id for candidate in candidates]}
        if reason:
            pending.append({**detail, "reason": reason})
        else:
            matches.append((orphan, kept, old_items, keep_items[0], evidence[orphan.program_id], detail))
    return items, matches, pending


def program_totals(session):
    qingming = catalog.Program.place_id == QINGMING
    total, orphans, park_programs, aliases = session.execute(select(
        func.count(), func.count().filter(catalog.Program.place_id.is_(None)), func.count().filter(qingming),
        func.coalesce(func.sum(func.cardinality(catalog.Program.aliases)).filter(qingming), 0),
    ).where(catalog.Program.publish_status == "published")).one()
    return {"published_programs": total, "published_orphans": orphans, "qingming_programs": park_programs,
            "qingming_aliases": aliases}


def migrate_references(session, replacements, program_ids):
    if not replacements:
        return {"basket_items": 0, "interest_snapshots": 0, "invalidated_candidates": 0}
    _, candidates = reference_counts(session, program_ids, replacements)
    prior_patch = runpy.run_path(str(PATCH_DIR.parent / "20261118-food-merge" / "merge.py"))
    result = prior_patch["migrate_references"](session, replacements)
    result["invalidated_candidates"] += session.execute(update(CandidatePlan).where(
        CandidatePlan.candidate_id.in_(candidates), CandidatePlan.status.in_(("draft", "confirmable")),
    ).values(status="invalidated")).rowcount
    return result


def run(session):
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PUBLICATION_LOCK})
    before = program_totals(session)
    published = list(session.scalars(select(catalog.Program).where(catalog.Program.publish_status == "published")
                                     .order_by(catalog.Program.program_id)))
    orphans = [program for program in published if program.place_id is None and program.legacy_kind == "program"]
    items, matches, pending = collect_matches(session, published, orphans)
    references_before, _ = reference_counts(session, [orphan.program_id for orphan in orphans],
                                            [item.item_id for orphan in orphans for item in items[orphan.program_id]])
    merged, replacements = {}, {}
    for orphan, kept, old_items, keep_item, evidence, detail in matches:
        reason = merge_program(session, orphan, kept, old_items, keep_item, evidence)
        if reason:
            pending.append({**detail, "reason": reason})
            continue
        merged[orphan.program_id] = kept.program_id
        replacements.update({item.item_id: keep_item.item_id for item in old_items})
    migrated = migrate_references(session, replacements, merged)
    return {"before": before, "references_before": references_before, "merged": merged,
            "pending": sorted(pending, key=lambda entry: entry["program_id"]),
            "migrated_references": migrated, "after": program_totals(session)}


def main():
    parser = argparse.ArgumentParser(description="Merge legacy orphan programs using D5 attribution evidence")
    parser.add_argument("db_url")
    args = parser.parse_args()
    url = make_url(args.db_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if (url.drivername != "postgresql+psycopg" or url.host != "127.0.0.1" or url.port != 5433
            or not url.database or url.database == "bianliang_dev" or url.query):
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
