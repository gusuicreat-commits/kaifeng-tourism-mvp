from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from bianliang.content.legacy_import import import_legacy
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import publish, validate_change_set
from bianliang.content.models import CatalogItem, Place, Program, ShowSession, Source
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from bianliang.planning.transfers import UnavailableTransferProvider
from tests.planning_helpers import document, enqueue, worker
from tests.test_planning_jobs import candidate, never_solve, outcome


@pytest.mark.realdata
def test_real_garden_estimates_missing_show_end_and_keeps_transfer_gap(db_session):
    root = Path(__file__).resolve().parents[2]
    path = root / "data/tourism.sqlite3"
    assert path.is_file(), "The S5 real-data acceptance requires the local S1 snapshot"
    import_legacy(path, root / "data/legacy-import", apply=True, session=db_session)
    target = date(2026, 10, 27)
    park = db_session.get(Place, "pl_wb_000001")
    assert park.name == "清明上河园" and park.place_type == "scenic"
    program = db_session.get(Program, "prg_hist_qms_program_055")
    assert program.place_id == park.place_id
    sessions_on_day = list(db_session.scalars(select(ShowSession).where(
        ShowSession.program_id == program.program_id, ShowSession.business_date == target)))
    assert sessions_on_day and all(row.ends_at is None for row in sessions_on_day)
    park_item = db_session.scalar(select(CatalogItem).where(CatalogItem.place_id == park.place_id))
    program_item = db_session.scalar(select(CatalogItem).where(CatalogItem.program_id == program.program_id))
    endpoint = db_session.scalar(select(Place).where(Place.place_id != park.place_id, Place.place_type == "scenic")
                                 .order_by(Place.place_id))
    doc = document(dates={"start_date": str(target), "end_date": str(target)}, visit_durations={},
                   start_point={"place_id": park.place_id, "label": park.name, "coordinate_system": "unknown"},
                   end_point={"place_id": endpoint.place_id, "label": endpoint.name, "coordinate_system": "unknown"})
    job = enqueue(db_session, [(park_item.item_id, "must"), (program_item.item_id, "want")], doc)
    db_session.flush()
    sessions = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False, join_transaction_mode="create_savepoint")
    worker(sessions, provider=UnavailableTransferProvider(), engine=never_solve).run_once()
    view = outcome(sessions, job.job_id)
    assert view["business_result"] == "need_facts" and view["status"] == "succeeded"
    assert {gap["field"] for gap in view["result_ref"]["gaps"]} == {"transfer"}
    assert not view["result_ref"]["needs"]
    db_session.expire_all()
    snapshot = db_session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
    assert snapshot["transfers"] == [] and snapshot["planner_input"] is None
    assert {row["kind"] for row in snapshot["activities"]} == {"park_visit", "session"}
    assert all(detail["visit_duration"]["basis"] != "session" for detail in snapshot["activity_details"].values()
               if detail.get("session_id"))
    assert snapshot["facts"]["place"][park.place_id]["validation_status"] == park.validation_status
    assert db_session.scalar(select(func.count()).select_from(CandidatePlan)) == 0


@pytest.mark.realdata
def test_demo_week_garden_candidate_covers_two_estimated_shows(db_session):
    root = Path(__file__).resolve().parents[2]
    import_legacy(root / "data/tourism.sqlite3", root / "data/legacy-import", apply=True, session=db_session)
    target = "2026-11-21"
    park_id = "pl_wb_000001"
    programs = {"prg_hist_qms_program_054", "prg_hist_qms_program_055"}
    patch = root / "data/v2-patches/20261119-city-week"
    records = [(kind, row) for kind in ("opening_rule", "show_session")
               for _, row in parse_file((patch / f"{kind}.json").read_bytes(), kind)
               if row["business_date"] == target and (row.get("place_id") == park_id or row.get("program_id") in programs)]
    sources = {source for _, row in records for source in row["source_ids"]}
    records += [(kind, row) for kind, row in parse_file((patch / "source.json").read_bytes(), "source")
                if row["source_id"] in sources and db_session.get(Source, row["source_id"]) is None]
    changes = create_change_set(db_session, records, title="S17 dated demo fixtures", source_note="D1 archive")
    assert validate_change_set(db_session, changes.change_set_id).status == "validated"
    publish(db_session, changes.change_set_id)
    endpoint = {"place_id": park_id, "label": "清明上河园", "coordinate_system": "unknown"}
    doc = document(dates={"start_date": target, "end_date": target}, visit_durations={}, start_point=endpoint, end_point=endpoint)
    park = db_session.scalar(select(CatalogItem).where(CatalogItem.place_id == park_id))
    shows = list(db_session.scalars(select(CatalogItem).where(CatalogItem.program_id.in_(programs))))
    assert len(shows) == 2
    job = enqueue(db_session, [(item.item_id, "must") for item in [park, *shows]], doc)
    sessions = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False, join_transaction_mode="create_savepoint")
    assert worker(sessions).run_once()
    saved = candidate(sessions, job.job_id)
    assert saved.status == "confirmable" and saved.review["issues"] == []
    park_visit = next(row for row in saved.day["activities"] if row["kind"] == "park_visit")
    activities = [row for row in saved.day["activities"] if row["kind"] == "session"]
    assert {row["item_id"] for row in activities} == {show.item_id for show in shows}
    assert all(row["visit_duration"]["basis"] != "session" and row["parent_activity_id"] == park_visit["activity_id"]
               and park_visit["start"] <= row["start"] < row["end"] <= park_visit["end"] for row in activities)
    assert park_visit["visit_duration"]["minutes"] == max(row["end"] for row in activities) - min(
        row["start"] for row in activities) + 45
    assert len([row for row in outcome(sessions, job.job_id)["result_ref"]["visit_duration_estimates"]
                if row["kind"] == "session"]) == 2
    assert db_session.scalar(select(func.count()).select_from(ShowSession).where(
        ShowSession.business_date == date.fromisoformat(target), ShowSession.ends_at.is_not(None))) == 0
