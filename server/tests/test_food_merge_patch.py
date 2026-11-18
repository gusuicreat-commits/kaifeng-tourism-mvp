from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from sqlalchemy import func, select

from bianliang.content import models as catalog
from bianliang.content.maintenance.models import ContentChangeSet
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace import service as workspace
from bianliang.workspace.models import BasketItem, Trip
from bianliang.workspace.schemas import BasketItemWrite
from tests.planning_helpers import COMMON


def test_food_merge_preserves_evidence_and_migrates_live_references(db_session, imported_data):
    path = Path(__file__).resolve().parents[2] / "data/v2-patches/20261118-food-merge/merge.py"
    spec = spec_from_file_location("food_merge_patch", path)
    patch = module_from_spec(spec)
    spec.loader.exec_module(patch)
    session = db_session
    session.add_all([
        catalog.Food(food_id="keep", name="保留菜", aliases=["常用名"], **COMMON),
        catalog.Vendor(vendor_id="v2", place_id="restaurant", **COMMON),
        catalog.Source(source_id="old-source", name="旧菜别名来源", source_type="fixture", **COMMON),
        Trip(owner_ref="food-merge-owner"),
    ])
    session.flush()
    session.add_all([
        catalog.CatalogItem(item_id="food:keep", item_type="food", title="保留菜", food_id="keep"),
        catalog.FoodSupply(supply_id="other-vendor", food_id="keep", vendor_id="v2", **COMMON),
        catalog.FactEvidence(object_type="food", object_id="f1", source_id="old-source", field="aliases", note="旧别名记录"),
    ])
    session.flush()
    trip = session.scalar(select(Trip).where(Trip.owner_ref == "food-merge-owner"))
    for item_id, priority, note in (("food:f1", "must", "旧菜备注"), ("food:keep", "want", "保留菜备注")):
        workspace.put_item(session, trip.trip_id, trip.owner_ref, item_id, BasketItemWrite(
            expected_revision=trip.basket_revision, priority=priority, note=note,
        ))
    previous, _ = workspace.confirm_interests(session, trip.trip_id, trip.owner_ref, trip.basket_revision)
    source_input = PlanningInputSnapshot(trip_id=trip.trip_id, interest_snapshot_id=previous.snapshot_id,
                                         requirement_revision_no=0, expense_revision=0, requirement_document={})
    session.add(source_input)
    session.flush()
    job = PlanningJob(trip_id=trip.trip_id, input_snapshot_id=source_input.input_snapshot_id,
                      kind="initial", status="succeeded", business_result="feasible")
    session.add(job)
    session.flush()
    candidate = CandidatePlan(trip_id=trip.trip_id, job_id=job.job_id, input_snapshot_id=source_input.input_snapshot_id,
                              status="confirmable", day={}, interest_outcomes=[{"item_id": "food:f1"}], coverage={},
                              meals=[], costs={}, assumptions=[], review={}, engine_version="test", policy_version="test",
                              contract_version="test", stop_reason="test", solve_seconds=0)
    session.add(candidate)
    session.flush()

    result = patch.run(session, {"keep": ("f1",)})
    assert result["groups"][0]["before"] == {"keep": 1, "f1": 1}
    assert result["groups"][0]["after"] == 2
    assert result["references"] == {"basket_items": 1, "interest_snapshots": 1, "invalidated_candidates": 1}
    assert session.get(catalog.Food, "keep").aliases == ["常用名", "糖糕", "SweetCake"]
    assert session.get(catalog.FoodSupply, "supply").food_id == "keep"
    assert session.get(catalog.CatalogItem, "food:f1").publish_status == "withdrawn"
    evidence = session.scalar(select(catalog.FactEvidence).where(catalog.FactEvidence.object_id == "keep",
                                                                 catalog.FactEvidence.source_id == "old-source"))
    assert (evidence.field, evidence.note) == ("aliases", "旧别名记录")
    basket = list(session.scalars(select(BasketItem).where(BasketItem.removed_at.is_(None))))
    assert [(row.item_id, row.priority, row.note) for row in basket] == [("food:keep", "must", "旧菜备注\n保留菜备注")]
    current = workspace.get_snapshot(session, trip.trip_id, trip.owner_ref, trip.current_interest_snapshot_id)
    assert current.snapshot_id != previous.snapshot_id
    assert [(row["item_id"], row["priority"]) for row in current.entries] == [("food:keep", "must")]
    assert {row["item_id"] for row in previous.entries} == {"food:f1", "food:keep"}
    assert candidate.status == "invalidated" and candidate.interest_outcomes == [{"item_id": "food:f1"}]
    assert source_input.interest_snapshot_id == previous.snapshot_id

    count = session.scalar(select(func.count()).select_from(ContentChangeSet))
    repeat = patch.run(session, {"keep": ("f1",)})
    assert repeat["groups"][0]["merged"] == []
    assert not any(repeat["references"].values())
    assert session.scalar(select(func.count()).select_from(ContentChangeSet)) == count
    assert trip.current_interest_snapshot_id == current.snapshot_id
