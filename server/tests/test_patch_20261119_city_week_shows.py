import json
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from bianliang.content.maintenance.imports import parse_file
from bianliang.content.maintenance.records import identity, record_schema


PACKAGE = Path(__file__).resolve().parents[2] / "data/v2-patches/20261119-city-week-shows"
WEEK = {date(2026, 11, day) for day in range(19, 26)}
CORE_SCENIC_PLACES = {
    "pl_wb_000002", "pl_wb_000003", "pl_wb_000004", "pl_wb_000006", "pl_wb_000010", "pl_wb_000016",
}


def read_json(path):
    return json.loads((PACKAGE / path).read_text(encoding="utf-8"))


def read_records(kind):
    return [row for _, row in parse_file((PACKAGE / f"{kind}.json").read_bytes(), kind)]


def test_patch_is_deterministic_and_importable(tmp_path):
    subprocess.run([sys.executable, str(PACKAGE / "build.py"), str(tmp_path)], check=True)
    assert {path.name for path in PACKAGE.glob("*.json")} == {"show_session.json", "source.json"}
    for kind in ("source", "show_session"):
        filename = f"{kind}.json"
        assert (tmp_path / filename).read_bytes() == (PACKAGE / filename).read_bytes()
        records = read_records(kind)
        ids = [identity(kind, record) for record in records]
        assert all(ids) and len(ids) == len(set(ids))
        for record in records:
            record_schema(kind).model_validate(record)
            assert record["validation_status"] == "unverified"
            assert record["planning_status"] == "reference"
            assert record["rights_status"] == "internal_only"
            assert record["business_status"] == "unknown"


def test_week_uses_existing_city_programs_and_their_own_stages():
    snapshot = read_json("evidence/demo_snapshot.json")
    assert set(snapshot["places"]) == CORE_SCENIC_PLACES
    combinations = Counter()
    for row in read_records("show_session"):
        program = snapshot["programs"][row["program_id"]]
        stage = snapshot["stages"][row["stage_place_id"]]
        assert program["place_id"] == stage["parent_place_id"] and program["place_id"] in CORE_SCENIC_PLACES
        assert stage["name"] == program["stage_name"]
        day = date.fromisoformat(row["business_date"])
        starts = datetime.fromisoformat(row["starts_at"])
        assert day in WEEK and starts.date() == day and starts.utcoffset() == timedelta(hours=8)
        assert row["ends_at"] is None and row.get("admission_deadline") is None
        assert "出发前以景区当日公示为准" in row["planning_note"]
        if row["program_id"] == "prg_wb_000011":
            assert "需提前预约" in row["planning_note"] and "是否另购演出票待核" in row["planning_note"]
        combinations[(row["program_id"], day, starts.strftime("%H:%M"))] += 1
    expected = {"prg_wb_000011": "11:00", "prg_wb_000020": "09:00", "prg_wb_000021": "09:30"}
    assert combinations == {(program_id, day, clock): 1 for day in WEEK for program_id, clock in expected.items()}


def test_every_show_links_to_timestamped_excerpt_with_matching_hash():
    observations = read_json("evidence/observations.json")
    sources = {row["source_id"]: row for row in read_records("source")}
    assert sources.keys() == observations["sources"].keys()
    for source_id, evidence in observations["sources"].items():
        source = sources[source_id]
        assert source["url"] == evidence["url"] and urlsplit(source["url"]).scheme == "https"
        assert datetime.fromisoformat(source["collected_at"]).date() == date(2026, 11, 18)
        assert source["collected_at"] == observations["collected_at"]
        assert evidence["excerpt"].strip()
        digest = sha256(evidence["excerpt"].encode("utf-8")).hexdigest()
        assert source["locator"] == f"evidence/observations.json#{source_id}; SHA256={digest}"
    used_sources = set()
    schedules = {row["program_id"]: row for row in observations["schedules"]}
    for row in read_records("show_session"):
        assert row["source_ids"] == schedules[row["program_id"]]["source_ids"]
        assert row["source_ids"] and set(row["source_ids"]) <= sources.keys()
        used_sources.update(row["source_ids"])
    assert used_sources == sources.keys()
