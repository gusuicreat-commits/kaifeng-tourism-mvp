import asyncio
from datetime import timedelta
import json
from pathlib import Path
import runpy

import pytest

from bianliang.assistant.client import ModelError, ScriptedModelClient
from bianliang.content import models as content
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.worker import Worker
from bianliang.planning.handler import make_handler
from bianliang.planning.facts import load_facts
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.planning.visit_durations import estimate, model_batch, place_estimate, resolve_model_estimates
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from tests.itinerary_helpers import BASE, confirm
from tests.maintenance_helpers import import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, document, enqueue, entries, lunch, prepared
from tests.test_multiday import overnight, solved, trip_document, trip_prepared
from tests.test_planning_jobs import candidate, outcome
from tests.test_workspace import OWNER

PACKAGE = Path(__file__).resolve().parents[2] / "data/v2-patches/20261118-visit-durations"


def test_duration_package_rebuilds_and_imports_reference_only(client, db_session, maintainer, planning_catalog):
    builder = runpy.run_path(str(PACKAGE / "build.py"))
    places = json.loads(builder["INVENTORY"].read_text())
    patch = builder["build"](PACKAGE / "source.csv", places["records"] if isinstance(places, dict) else places)
    assert patch == json.loads((PACKAGE / "place.json").read_text())
    records = patch["records"]
    assert len(records) == 12
    assert sum(len(row["payload"]["suggested_stay_range"]["sources"]) for row in records) == 14
    references = {row["object_id"]: row["payload"]["suggested_stay_range"] for row in records}
    inventory = {row["fact_id"]: row for row in (places["records"] if isinstance(places, dict) else places)
                 if row["kind"] == "place"}
    for record in records:
        identity = record["object_id"]
        row = planning_catalog.place(identity)
        row.name = inventory[identity]["name"]
        row.revision = record["base_revision"]
    db_session.commit()
    publish(client, validate(client, import_records(client, "place", records)))
    db_session.expire_all()
    rows = load_facts(db_session)["place"]
    for identity, reference in references.items():
        row = db_session.get(content.Place, identity)
        assert row.validation_status == "unverified" and row.planning_status == "reference"
        assert row.suggested_stay_range == reference
    assert place_estimate(rows["pl_wb_000007"], {})["minutes"] == 150
    assert place_estimate(rows["pl_wb_000009"], {})["minutes"] == 120


@pytest.mark.parametrize("kind,name,minutes", [("theme_park", "合成主题园", 180), ("scenic", "清明上河园", 180),
    ("scenic", "合成景点", 90), ("museum", "合成博物馆", 90), ("scenic", "合成寺", 60),
    ("night_market", "合成夜市", 60), ("other", "合成地点", 60)])
def test_type_defaults(kind, name, minutes):
    result = place_estimate({"place_id": "default", "place_type": kind, "name": name}, {})
    assert (result["basis"], result["minutes"]) == ("type_default", minutes)


@pytest.mark.parametrize("reply", [ModelError("fixture"), "not JSON", {"park": {"minutes": 481, "explanation": "超出范围"}},
    {"park": {"minutes": True, "explanation": "类型错误"}}, {"park": {"minutes": 20, "explanation": " "}}])
def test_invalid_model_result_is_not_an_estimate(reply):
    assert asyncio.run(model_batch(ScriptedModelClient([reply]), [{"place_id": "park"}])) == {}


def test_model_timeout_falls_back(monkeypatch):
    async def slow(*args):
        await asyncio.sleep(1)

    monkeypatch.setattr("bianliang.planning.visit_durations.MODEL_TIMEOUT_SECONDS", 0.01)
    result = asyncio.run(model_batch(ScriptedModelClient([slow]), [{"place_id": "park"}]))
    assert place_estimate({"place_id": "park", "place_type": "scenic", "name": "园"}, result)["basis"] == "type_default"


def test_batch_reuses_only_valid_estimates_until_place_revision_changes(planning_sessions, db_session):
    selected = entries(db_session, [("place:park", "must"), ("place:otherpark", "must"),
                                    ("program:show1", "want"), ("vendor:vendor1", "want")])
    doc = document(visit_durations={})
    rows = load_facts(db_session)
    client = ScriptedModelClient([{"park": {"minutes": 140, "explanation": "考虑园内两个节目。"},
                                   "otherpark": {"minutes": 999, "explanation": "无效"}}])
    first = resolve_model_estimates(planning_sessions, selected[:2], doc, rows, client)
    assert first == {"park": estimate(140, "model_estimate", "考虑园内两个节目。")}
    assert len(client.calls) == 1
    contexts = json.loads(client.calls[0]["messages"][1]["content"])
    assert [row["place_id"] for row in contexts] == ["park", "otherpark"]
    assert contexts[0]["program_count"] == 2 and contexts[0]["opening_windows_minutes"] == [[480, 1200]]
    second = ScriptedModelClient([ModelError("fixture"), {"park": {"minutes": 150, "explanation": "地点资料更新。"}}])
    assert resolve_model_estimates(planning_sessions, selected, doc, rows, second) == {}
    assert [row["place_id"] for row in json.loads(second.calls[0]["messages"][1]["content"])] == ["otherpark"]
    rows["place"]["park"]["revision"] += 1
    assert resolve_model_estimates(planning_sessions, selected[:1], doc, rows, second)["park"]["minutes"] == 150


def test_estimated_park_total_includes_fixed_programs(db_session, planning_catalog):
    db_session.get(content.Place, "park").suggested_stay_min = 180
    snapshot = prepared(db_session, [("place:park", "must"), ("program:show1", "must"), ("program:show2", "must")],
                        document(visit_durations={"program:show1": {"minutes": 180}}))
    result = solved(snapshot)
    schedule = {row.activity_id: row.end - row.start for row in result.schedule}
    assert sorted(schedule.values()) == [30, 30, 135]
    assert all(snapshot["activity_details"][row["activity_id"]]["visit_duration"]["basis"] == "session"
               for row in snapshot["activities"] if row["kind"] == "session")


def test_authorized_meal_and_snack_defaults(db_session, planning_catalog):
    db_session.get(content.Vendor, "vendor2").cuisine = "小吃"
    # vendor1 也卖 cake 时两项会合成一站（总纲第 6 节）；这里只看 vendor2 的小吃默认时长，所以去掉 vendor1 的供应。
    db_session.delete(db_session.get(content.FoodSupply, "supply:cake:vendor1"))
    db_session.flush()
    selections = [("vendor:vendor1", "must"), ("food:cake", "must")]
    snapshot = prepared(db_session, selections, document(visit_durations={}, meal_authorizations=lunch(stay=35)))
    choices = [(row, snapshot["activity_details"][row["activity_id"]]) for row in snapshot["activities"]]
    assert any(detail.get("estimated_meal") == "lunch" and row["duration_min"] == 35 and row["satisfies_meals"]
               for row, detail in choices if row["item_id"] == "vendor:vendor1")
    assert any(detail.get("vendor_id") == "vendor2" and row["duration_min"] == 20 and not row["satisfies_meals"]
               for row, detail in choices if row["item_id"] == "food:cake")
    assert not snapshot["needs"]
    single_vendor = prepared(db_session, selections[:1], document(visit_durations={}, meal_authorizations=lunch(stay=35)))
    result = solved(single_vendor)
    meal, = result.schedule
    assert meal.end - meal.start == 35
    assert single_vendor["activity_details"][meal.activity_id]["estimated_meal"] == "lunch"


def test_two_days_freeze_four_estimates_and_confirm(client, db_session, planning_sessions, planning_catalog):
    names = {"place:park": "清明上河园", "place:otherpark": "开封府", "vendor:vendor1": "第一楼", "vendor:vendor2": "黄家老店"}
    db_session.get(content.Place, "park").name = names["place:park"]
    place = db_session.get(content.Place, "otherpark")
    place.name, place.suggested_stay_range = names["place:otherpark"], {"min_minutes": 120, "max_minutes": 180}
    for item_id, name in names.items():
        db_session.get(content.CatalogItem, item_id).title = name
    day_two = str(DAY + timedelta(days=1))
    for place_id in ("otherpark", "restaurant2"):
        planning_catalog.opening(place_id, day=DAY + timedelta(days=1))
    selections = [(item, "must") for item in names]
    doc = trip_document(visit_durations={}, day_assignments=dict(zip(names, [str(DAY), day_two, str(DAY), day_two])))
    initial = enqueue(db_session, selections, doc)
    lodging = overnight()
    put_overnight(db_session, initial.trip_id, OWNER["X-BL-Owner"], DAY,
                  OvernightWrite(expected_lodging_revision=0, kind="user_booked", place=lodging["place"],
                                 quote=lodging["quote"], provenance={"channel": "card"}))
    job = enqueue(db_session, [], trip_id=initial.trip_id)
    db_session.commit()
    model = ScriptedModelClient([{"park": {"minutes": 175, "explanation": "按园内活动规模估计。"}}])
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=FixtureTransferProvider(default_minutes=5), model_client=model))
    assert Worker(planning_sessions, handlers=handlers).run_once()
    view = outcome(planning_sessions, job.job_id)
    assert view["business_result"] == "feasible", view
    assert not view["result_ref"]["needs"]
    assert len(view["result_ref"]["visit_duration_estimates"]) == len(names)
    saved = candidate(planning_sessions, job.job_id)
    assert saved.status == "confirmable", saved.review
    expected = {"place:park": (175, "model_estimate"), "place:otherpark": (150, "data"),
                "vendor:vendor1": (45, "meal_default"), "vendor:vendor2": (45, "meal_default")}
    assert {row["item_id"]: (row["duration_min"], row["visit_duration"]["basis"])
            for day in saved.days for row in day["activities"]} == expected
    db_session.expire_all()
    frozen = db_session.get(PlanningInputSnapshot, job.input_snapshot_id)
    assert len([detail for detail in frozen.fact_snapshot["activity_details"].values() if detail.get("visit_duration")]) == 4
    confirm(client, saved)
    response = client.get(f"{BASE}/{job.trip_id}/itinerary", headers=OWNER)
    assert response.status_code == 200
    assert {row["item_id"]: (row["duration_min"], row["visit_duration"]["basis"])
            for day in response.json()["days"] for row in day["activities"]} == expected


def test_explicit_duration_overrides_data_and_meal(db_session, planning_catalog):
    db_session.get(content.Place, "park").suggested_stay_min = 120
    snapshot = trip_prepared(db_session, [("place:park", "must"), ("vendor:vendor1", "must")],
                             trip_document(count=1, visit_durations={"place:park": {"minutes": 60}, "vendor:vendor1": {"minutes": 50}},
                                           meal_authorizations=lunch(stay=35)))
    for row in snapshot["activities"]:
        if row["item_id"]:
            assert row["duration_min"] == (60 if row["item_id"] == "place:park" else 50)
            assert snapshot["activity_details"][row["activity_id"]]["visit_duration"]["basis"] == "user"
