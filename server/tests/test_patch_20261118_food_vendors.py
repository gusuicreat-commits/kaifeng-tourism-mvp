from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from bianliang.content.maintenance.imports import parse_file
from bianliang.content.maintenance.records import identity, record_schema
from bianliang.planner.meals import MEAL_NAMES, serves_meal


PATCH = Path(__file__).resolve().parents[2] / "data/v2-patches/20261118-food-vendors"
KINDS = ("food_supply", "food", "vendor", "source")
EXCLUDED = {f"ven_wb_{number:06d}" for number in (4, 6, 15, 27, 28, 31)}
TIER_PREFIXES = ("分店平台菜式", "分店食客", "依据店名，未见菜单")


def read_json(filename):
    return json.loads((PATCH / filename).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def records():
    return {kind: [row for _, row in parse_file((PATCH / f"{kind}.json").read_bytes(), kind)] for kind in KINDS}


def test_maintenance_schema_unique_ids_and_sources(records):
    sources = {row["source_id"] for row in records["source"]}
    for kind, rows in records.items():
        ids = set()
        for row in rows:
            payload = row.get("payload", row)
            record_schema(kind).model_validate(payload)
            object_id = identity(kind, payload)
            assert object_id and object_id not in ids
            ids.add(object_id)
            if kind != "source":
                assert payload["source_ids"] and set(payload["source_ids"]) <= sources


def test_supplies_cover_in_scope_vendors_without_duplicate_pairs(records):
    snapshot = read_json("evidence/demo_snapshot.json")
    base_ids = {supply_id for supply_id, _, _ in snapshot["supplies"]}
    base_pairs = {(vendor_id, food_id) for _, vendor_id, food_id in snapshot["supplies"]}
    new_foods = {row["food_id"] for row in records["food"]}
    assert new_foods.isdisjoint(snapshot["foods"])
    assert {row["name"] for row in records["food"]}.isdisjoint(snapshot["foods"].values())
    new_pairs = set()
    for row in records["food_supply"]:
        pair = (row["vendor_id"], row["food_id"])
        assert pair[0] in snapshot["vendors"] and pair[0] not in EXCLUDED
        assert pair[1] in snapshot["foods"] or pair[1] in new_foods
        assert pair not in base_pairs and pair not in new_pairs
        assert row["supply_id"] not in base_ids
        assert row["validation_status"] == "unverified" and row["business_status"] == "unknown"
        assert row["planning_status"] == "reference" and row["evidence_note"].strip()
        new_pairs.add(pair)
    assert snapshot["vendors"].keys() - {vendor_id for vendor_id, _ in base_pairs | new_pairs} == {
        "ven_wb_000027", "ven_wb_000031",
    }
    assert {("ven_wb_000018", "food_wb_000018"), ("ven_wb_000019", "food_wb_000016")} <= new_pairs
    assert new_foods <= {food_id for _, food_id in new_pairs}


def test_evidence_hashes_tiers_and_store_name_support(records):
    excerpts = read_json("evidence/excerpts.json")
    for row in records["source"]:
        key = row["source_id"].removeprefix("src_d3_")
        evidence = excerpts[key]
        digest = sha256(evidence["raw_text"].encode("utf-8")).hexdigest()
        assert evidence["sha256"] == digest
        assert digest in row["locator"] and key in row["locator"]
        assert row["url"] == evidence["url"] and row["url"].startswith("https://")
        assert datetime.fromisoformat(evidence["collected_at"]).utcoffset() is not None
    tiers = Counter()
    for row in records["food_supply"]:
        tier, = [prefix for prefix in TIER_PREFIXES if row["planning_note"].startswith(prefix)]
        tiers[tier] += 1
        primary = excerpts[row["source_ids"][0].removeprefix("src_d3_")]
        assert primary["raw_text"] in row["evidence_note"]
        if tier == TIER_PREFIXES[2]:
            assert primary["source_type"] == "map"
            dish_tokens = {"food_wb_000001": "灌汤", "food_wb_000008": "锅贴", "food_wb_000015": "胡辣汤"}
            assert dish_tokens[row["food_id"]] in primary["name"]
    assert tiers == dict(zip(TIER_PREFIXES, (4, 6, 8)))


def test_retail_vendor_loses_meals_without_unrelated_changes(records):
    update, = records["vendor"]
    original = read_json("evidence/demo_snapshot.json")["retail_vendor"]
    payload = update["payload"]
    assert update["operation"] == "update" and update["base_revision"] == original["revision"]
    assert payload["vendor_id"] not in EXCLUDED
    assert {key: value for key, value in payload.items() if key not in {"meal_periods", "planning_note", "source_ids"}} == {
        key: value for key, value in original.items() if key not in {"meal_periods", "planning_note", "revision"}
    }
    assert not any(serves_meal(payload["meal_periods"], meal) for meal in MEAL_NAMES)


def test_offline_build_reproduces_shipped_json(tmp_path):
    subprocess.run([sys.executable, str(PATCH / "build.py"), str(tmp_path)], check=True)
    for name in [*(f"{kind}.json" for kind in KINDS), "evidence/excerpts.json"]:
        assert (tmp_path / name).read_bytes() == (PATCH / name).read_bytes()
