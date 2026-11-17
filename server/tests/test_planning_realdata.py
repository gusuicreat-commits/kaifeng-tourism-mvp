from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from bianliang.content.legacy_import import import_legacy
from bianliang.content.models import CatalogItem, Place, Program, ShowSession
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from bianliang.planning.transfers import UnavailableTransferProvider
from tests.planning_helpers import document, enqueue, worker
from tests.test_planning_jobs import never_solve, outcome


@pytest.mark.realdata
def test_real_garden_program_keeps_actual_missing_duration_session_end_and_transfers(db_session):
    root = Path(__file__).resolve().parents[2]
    path = root / "data/tourism.sqlite3"
    assert path.is_file(), "The S5 real-data acceptance requires the local S1 snapshot"
    import_legacy(path, root / "frontend/src/data", apply=True, session=db_session)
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
    # Missing user-confirmed duration takes precedence; facts are returned at the same time.
    assert view["business_result"] == "need_user_info" and view["status"] == "succeeded"
    assert {gap["field"] for gap in view["result_ref"]["gaps"]} == {"visit_durations", "session_end", "transfer"}
    assert any(gap["field"] == "visit_durations" and gap["suggestion"] is None for gap in view["result_ref"]["needs"])
    db_session.expire_all()
    snapshot = db_session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
    assert snapshot["transfers"] == [] and snapshot["activities"] == [] and snapshot["planner_input"] is None
    assert snapshot["facts"]["place"][park.place_id]["validation_status"] == park.validation_status
    assert db_session.scalar(select(func.count()).select_from(CandidatePlan)) == 0
