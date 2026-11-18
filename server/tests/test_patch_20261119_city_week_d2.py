from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

import pytest

from bianliang.content.maintenance.imports import parse_file
from bianliang.content.maintenance.records import identity, record_schema


ROOT = Path(__file__).resolve().parents[2] / "data/v2-patches"
D1 = ROOT / "20261119-city-week"
D2 = ROOT / "20261119-city-week-d2"
WEEK = {date(2026, 11, day).isoformat() for day in range(19, 26)}
GIANT_HORSE = "prg_hist_qms_program_001"
EXCLUDED = {f"pl_wb_vendor_{number:06d}" for number in (4, 6, 15, 27, 28, 31)}
PAUSED = {"jiaoyulu", "lankaowenhua", "zhangzhuang", "yunuo", "qifeng", "yuefeimiao", "aisijia", "yudian"}


def read_records(directory, kind):
    return [row for _, row in parse_file((directory / f"{kind}.json").read_bytes(), kind)]


@pytest.fixture(scope="module")
def records():
    return {kind: read_records(D2, kind) for kind in ("opening_rule", "show_session", "source")}


def test_maintenance_schema_unique_ids_and_sourced_reference_facts(records):
    new_sources = {row["source_id"] for row in records["source"]}
    old_sources = {row["source_id"] for row in read_records(D1, "source")}
    assert new_sources.isdisjoint(old_sources)
    for kind, rows in records.items():
        seen = set()
        for row in rows:
            payload = row.get("payload", row)
            object_id = identity(kind, payload)
            assert object_id and object_id not in seen
            seen.add(object_id)
            record_schema(kind).model_validate(payload)
            assert payload["planning_status"] == "reference"
            assert payload["validation_status"] == "unverified"
            assert payload["business_status"] == "unknown"
            assert payload["is_demo"] is False
            if kind != "source":
                assert payload["business_date"] in WEEK
                assert new_sources.intersection(payload["source_ids"])
                assert set(payload["source_ids"]) <= new_sources | old_sources
            for field in ("place_id", "stage_place_id"):
                assert payload.get(field) not in PAUSED | EXCLUDED


def test_every_eligible_vendor_has_one_conservative_rule_each_day(records):
    vendors = {row["payload"]["place_id"] for row in read_records(D1, "vendor")}
    assert len(vendors) == 26 and vendors.isdisjoint(EXCLUDED)
    pairs = Counter((row["place_id"], row["business_date"]) for row in records["opening_rule"])
    assert pairs == {(place, day): 1 for place in vendors for day in WEEK}
    for row in records["opening_rule"]:
        day = date.fromisoformat(row["business_date"])
        opens, closes = (datetime.fromisoformat(row[key]) for key in ("opens_at", "closes_at"))
        assert opens.date() == day and closes > opens
        assert closes <= datetime.fromisoformat(row["effective_to"])
        assert row.get("ticket_required") is None
        assert "常规营业时间展开" in row["planning_note"]
        assert row["raw_text"]
    saturday = {row["place_id"]: row for row in records["opening_rule"] if row["business_date"] == "2026-11-21"}
    first_floor = saturday["pl_wb_vendor_000001"]
    assert first_floor["opens_at"].endswith("T10:30:00+08:00")
    assert first_floor["closes_at"].endswith("T14:00:00+08:00")
    assert "17:30-21:00" in first_floor["raw_text"]
    assert saturday["pl_wb_vendor_000002"]["closes_at"].endswith("T20:00:00+08:00")
    assert saturday["pl_wb_vendor_000021"]["opens_at"].endswith("T11:30:00+08:00")


def test_show_updates_cover_selected_programs_and_preserve_d1_schedule(records):
    original = {row["session_id"]: row for row in read_records(D1, "show_session")}
    evidence = json.loads((D2 / "evidence/program_evidence.json").read_text())
    approved = {row["program_id"]: row for row in evidence if "duration_minutes" in row}
    selected = {key for key, row in original.items() if row["program_id"] in approved and row["business_date"] in WEEK}
    assert len(approved) == 4 and len(selected) == 83
    assert {row["payload"]["session_id"] for row in records["show_session"]} == selected
    giant_by_day = defaultdict(int)
    for row in records["show_session"]:
        assert row["operation"] == "update" and row["base_revision"] == 1
        payload = row["payload"]
        before = original[payload["session_id"]]
        assert before["ends_at"] is None
        assert {key: val for key, val in payload.items() if key not in {"ends_at", "planning_note", "source_ids"}} == {
            key: val for key, val in before.items() if key not in {"ends_at", "planning_note", "source_ids"}}
        proof = approved[payload["program_id"]]
        assert set(payload["source_ids"]) == set(before["source_ids"]) | {proof["source_id"]}
        start, end = (datetime.fromisoformat(payload[key]) for key in ("starts_at", "ends_at"))
        assert start.date().isoformat() in WEEK and end > start
        assert end - start == timedelta(minutes=proof["duration_minutes"])
        assert proof["excerpt"] in payload["planning_note"]
        if payload["program_id"] == GIANT_HORSE:
            giant_by_day[payload["business_date"]] += 1
    assert giant_by_day == dict.fromkeys(WEEK - {"2026-11-23"}, 8)


def test_evidence_excerpts_have_capture_time_url_and_matching_digest(records):
    sources = {row["source_id"]: row for row in records["source"]}
    linked = set()
    for file in ("vendor_hours.json", "program_evidence.json"):
        for row in json.loads((D2 / "evidence" / file).read_text()):
            assert row["url"].startswith("https://")
            assert datetime.fromisoformat(row["collected_at"]).date() == date(2026, 11, 18)
            assert sha256(row["excerpt"].encode()).hexdigest() == row["sha256"]
            if source_id := row.get("source_id"):
                source = sources[source_id]
                assert source["url"] == row["url"] and source["collected_at"] == row["collected_at"]
                assert source["locator"] == f"evidence/{file}#{source_id}; SHA256={row['sha256']}"
                linked.add(source_id)
    assert linked == sources.keys()
