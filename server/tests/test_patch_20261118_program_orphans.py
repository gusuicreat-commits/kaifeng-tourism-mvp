from pathlib import Path
import runpy

import pytest
from sqlalchemy import func, select

from bianliang.content import models as catalog
from bianliang.content.maintenance.models import ContentChangeSet
from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace import service as workspace
from bianliang.workspace.models import BasketItem, Trip
from bianliang.workspace.schemas import BasketItemWrite
from tests.planning_helpers import COMMON


@pytest.fixture
def patch(db_session):
    path = Path(__file__).resolve().parents[2] / "data/v2-patches/20261118-program-orphans/cleanup.py"
    patch = runpy.run_path(str(path))
    db_session.add_all([
        catalog.Place(place_id=patch["QINGMING"], name="清明上河园", place_type="scenic", **COMMON),
        catalog.Place(place_id=patch["WANSHUI"], name="万岁山武侠城", place_type="scenic", **COMMON),
        catalog.Source(source_id="official", name="清园节目单", source_type="fixture",
                       url="http://www.qmsyun.com/Mobile_page/o_program.php", **COMMON),
    ])
    db_session.flush()
    return patch


def add_program(session, program_id, name, place_id=None, item_id=None, summary=None, **fields):
    program = catalog.Program(program_id=program_id, name=name, place_id=place_id,
                              legacy_kind="program" if place_id is None else None, **(COMMON | fields))
    session.add(program)
    session.flush()
    item = catalog.CatalogItem(item_id=item_id or f"program:{program_id}", item_type="program", program_id=program_id,
                               title=name, summary=summary)
    session.add(item)
    session.flush()
    return program, item


def add_evidence(session, program, note):
    session.add(catalog.FactEvidence(object_type="program", object_id=program.program_id, source_id="official",
                                     field="description", note=note))
    session.flush()


def test_merge_preserves_sources_and_old_name_search_and_is_idempotent(db_session, client, patch):
    retired, old_item = add_program(db_session, "old", "《龙·舞》", item_id="legacy-catalog-item", aliases=["舞龙"],
                                    description="节目介绍", stage_name="四方院", summary="节目摘要", notes="原备注")
    kept, keep_item = add_program(db_session, "kept", "龙舞", patch["QINGMING"], notes="已有备注", aliases=["龙舞别称"])
    add_evidence(db_session, retired, "原节目证据")
    add_evidence(db_session, kept, "正本证据")

    result = patch["run"](db_session)
    assert result["merged"] == {"old": "kept"} and not result["pending"]
    assert (retired.publish_status, old_item.publish_status) == ("withdrawn", "withdrawn")
    assert kept.aliases == ["龙舞别称", "《龙·舞》", "舞龙"]
    assert (kept.description, kept.stage_name, kept.notes, keep_item.summary) == ("节目介绍", "四方院", "已有备注", "节目摘要")
    assert kept.validation_status == "unverified"
    evidence = db_session.scalars(select(catalog.FactEvidence).where(catalog.FactEvidence.object_id == "kept")).one()
    assert evidence.note == "正本证据\n原节目证据"
    assert client.get(f"/api/v2/catalog/{old_item.item_id}").status_code == 404
    for query in ({}, {"q": retired.name}, {"q": "舞龙"}):
        response = client.get("/api/v2/catalog", params={"type": "program", **query})
        assert response.status_code == 200
        assert [item["item_id"] for item in response.json()["items"]] == [keep_item.item_id]

    counts = db_session.scalar(select(func.count()).select_from(ContentChangeSet))
    revision = kept.revision
    repeat = patch["run"](db_session)
    assert repeat["merged"] == {} and repeat["before"] == repeat["after"]
    assert not any(repeat["migrated_references"].values())
    assert kept.revision == revision
    assert db_session.scalar(select(func.count()).select_from(ContentChangeSet)) == counts


@pytest.mark.parametrize("different_stage,keep_matches", [("四方院", False), ("梁山书场", True)])
def test_multiple_park_candidates_use_stage_or_stay_pending(db_session, patch, different_stage, keep_matches):
    retired, old_item = add_program(db_session, "old", "烟火秀", stage_name="四方院")
    add_evidence(db_session, retired, "节目证据")
    add_program(db_session, "same", "烟火秀", patch["QINGMING"], stage_name="四方院")
    add_program(db_session, "other", "烟火秀", patch["QINGMING"], stage_name=different_stage)

    result = patch["run"](db_session)
    if keep_matches:
        assert result["merged"] == {"old": "same"} and not result["pending"]
    else:
        assert result["merged"] == {}
        assert result["pending"] == [{"program_id": "old", "name": "烟火秀", "candidates": ["other", "same"],
                                      "reason": "ambiguous_target"}]
        assert (retired.publish_status, old_item.publish_status) == ("published", "published")


@pytest.mark.parametrize("has_source", [False, True])
def test_cross_park_match_requires_attribution(db_session, patch, has_source):
    retired, _ = add_program(db_session, "program_qm_104", "燕青打擂")
    add_program(db_session, "qingming", "燕青打擂", patch["QINGMING"], stage_name="四方院")
    wansui, _ = add_program(db_session, "wansui", "燕青打擂", patch["WANSHUI"])
    if has_source:
        add_evidence(db_session, retired, "清园节目证据")

    result = patch["run"](db_session)
    assert wansui.publish_status == "published"
    if has_source:
        assert result["merged"] == {retired.program_id: "qingming"} and not result["pending"]
    else:
        assert result["merged"] == {} and result["pending"][0]["reason"] == "park_not_established"


def add_candidate(session, trip, interest, status, facts, day):
    planning_input = PlanningInputSnapshot(trip_id=trip.trip_id, interest_snapshot_id=interest.snapshot_id,
                                           requirement_revision_no=0, expense_revision=0, requirement_document={},
                                           fact_snapshot=facts)
    session.add(planning_input)
    session.flush()
    job = PlanningJob(trip_id=trip.trip_id, input_snapshot_id=planning_input.input_snapshot_id,
                      kind="initial", status="succeeded", business_result="feasible")
    session.add(job)
    session.flush()
    candidate = CandidatePlan(trip_id=trip.trip_id, job_id=job.job_id, input_snapshot_id=planning_input.input_snapshot_id,
                              status=status, day=day, interest_outcomes=[], coverage={}, meals=[], costs={}, assumptions=[],
                              review={}, engine_version="test", policy_version="test", contract_version="test",
                              stop_reason="test", solve_seconds=0)
    session.add(candidate)
    session.flush()
    return candidate


def test_merge_migrates_live_references_and_preserves_history(db_session, patch):
    retired, old_item = add_program(db_session, "old", "龙舞", item_id="legacy-catalog-item")
    _, keep_item = add_program(db_session, "kept", "龙舞", patch["QINGMING"])
    add_evidence(db_session, retired, "旧来源")
    trip = Trip(owner_ref="program-merge-owner")
    db_session.add(trip)
    db_session.flush()
    for item in (old_item, keep_item):
        workspace.put_item(db_session, trip.trip_id, trip.owner_ref, item.item_id, BasketItemWrite(
            expected_revision=trip.basket_revision, priority="must" if item is old_item else "want",
        ))
    interest, _ = workspace.confirm_interests(db_session, trip.trip_id, trip.owner_ref, trip.basket_revision)
    candidate = add_candidate(db_session, trip, interest, "confirmable", {}, {})
    confirmed = add_candidate(db_session, trip, interest, "confirmed", {}, {"program_id": retired.program_id})
    version = ItineraryVersion(trip_id=trip.trip_id, version_no=1, source_candidate_id=confirmed.candidate_id,
                               input_snapshot_id=confirmed.input_snapshot_id, content={"item_id": old_item.item_id},
                               fact_refs=[{"object_id": retired.program_id}], engine_version="test", policy_version="test",
                               contract_version="test")
    db_session.add(version)
    db_session.flush()

    other_trip = Trip(owner_ref="program-reference-only-owner")
    db_session.add(other_trip)
    db_session.flush()
    workspace.put_item(db_session, other_trip.trip_id, other_trip.owner_ref, keep_item.item_id,
                       BasketItemWrite(expected_revision=0, priority="want"))
    other_interest, _ = workspace.confirm_interests(db_session, other_trip.trip_id, other_trip.owner_ref,
                                                    other_trip.basket_revision)
    by_fact = add_candidate(db_session, other_trip, other_interest, "confirmable", {retired.program_id: {}}, {})
    by_activity = add_candidate(db_session, other_trip, other_interest, "draft", {}, {"program_id": retired.program_id})
    unaffected = add_candidate(db_session, other_trip, other_interest, "confirmable", {}, {})

    result = patch["run"](db_session)
    assert result["references_before"] == {"baskets": 1, "basket_items": 1, "interest_snapshots": 1, "candidates": 4,
                                           "itinerary_versions": 1}
    assert result["migrated_references"] == {"basket_items": 1, "interest_snapshots": 1, "invalidated_candidates": 3}
    basket = db_session.scalars(select(BasketItem).where(BasketItem.trip_id == trip.trip_id,
                                                         BasketItem.removed_at.is_(None))).one()
    assert (basket.item_id, basket.priority) == (keep_item.item_id, "must")
    current = workspace.get_snapshot(db_session, trip.trip_id, trip.owner_ref, trip.current_interest_snapshot_id)
    assert [entry["item_id"] for entry in current.entries] == [keep_item.item_id]
    assert {entry["item_id"] for entry in interest.entries} == {old_item.item_id, keep_item.item_id}
    assert all(row.status == "invalidated" for row in (candidate, by_fact, by_activity))
    assert unaffected.status == "confirmable"
    assert by_activity.day == {"program_id": retired.program_id}
    assert confirmed.status == "confirmed"
    assert version.content == {"item_id": old_item.item_id}
    assert version.fact_refs == [{"object_id": retired.program_id}]
