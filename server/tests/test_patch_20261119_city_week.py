from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from bianliang.content.maintenance.imports import parse_file
from bianliang.content.maintenance.records import MODELS, identity, record_schema


PATCH = Path(__file__).resolve().parents[2] / "data/v2-patches/20261119-city-week"
WEEK = {date(2026, 11, day).isoformat() for day in range(19, 26)}
HISTORICAL_WEEK = {date(2024, 10, day).isoformat() for day in range(1, 8)}
COUNTS = {
    "opening_rule": 140, "show_session": 3200, "program": 4, "source": 106, "place": 1,
    "ticket_product": 19, "price_rule": 19, "ticket_coverage": 24, "vendor": 26, "food_supply": 1,
}
PAUSED_PLACES = {"jiaoyulu", "lankaowenhua", "zhangzhuang", "yunuo", "qifeng", "yuefeimiao", "aisijia", "yudian"}
EXCLUDED_VENDORS = {f"ven_wb_{number:06d}" for number in (4, 6, 15, 27, 28, 31)}


@pytest.fixture(scope="module")
def records():
    return {file.stem: [row for _, row in parse_file(file.read_bytes(), file.stem)]
            for file in PATCH.glob("*.json")}


def payload(row):
    return row.get("payload", row)


def test_files_match_maintenance_schema_with_unique_sourced_facts(records):
    assert {kind: len(rows) for kind, rows in records.items()} == COUNTS
    assert records.keys() <= MODELS.keys()
    sources = {row["source_id"] for row in records["source"]}
    for kind, rows in records.items():
        ids = set()
        for row in rows:
            data = payload(row)
            object_id = identity(kind, data)
            assert object_id and object_id not in ids, (kind, object_id)
            ids.add(object_id)
            record_schema(kind).model_validate(data)
            if kind != "source":
                assert data["source_ids"] and set(data["source_ids"]) <= sources, (kind, object_id)
            if kind != "ticket_coverage":
                assert data["planning_status"] == "reference"
                assert data["validation_status"] == "unverified"
                assert data["is_demo"] is False
                assert datetime.fromisoformat(data["observed_at"]).date() == date(2026, 11, 18)


def test_scope_excludes_paused_places_and_unresolved_vendors(records):
    for rows in records.values():
        for row in rows:
            data = payload(row)
            assert PAUSED_PLACES.isdisjoint(data.get(key) for key in (
                "place_id", "parent_place_id", "covered_id", "object_id", "stage_place_id",
            ))
            assert data.get("vendor_id") not in EXCLUDED_VENDORS
            assert data.get("place_id") != "pl_wb_vendor_000027"
    ticket_places = {row["ticket_product_id"]: row["place_id"] for row in records["ticket_product"]}
    for row in records["price_rule"]:
        assert ticket_places[row["object_id"]] != "pl_wb_000012"
        assert row["effective_from"] == "2026-11-18T00:00:00+08:00"
        assert row["effective_to"] == "2026-11-26T00:00:00+08:00"
    assert records["food_supply"][0]["food_id"] == "food_wb_000017"


def assert_daily_period(row):
    day = date.fromisoformat(row["business_date"])
    assert row["effective_from"] == f"{day}T00:00:00+08:00"
    assert row["effective_to"] == f"{day + timedelta(days=1)}T00:00:00+08:00"


def test_opening_week_uses_conservative_windows_and_keeps_overnight_close(records):
    rules = {(row["place_id"], row["business_date"]): row for row in records["opening_rule"]}
    assert len(rules) == 140
    assert Counter(day for _, day in rules) == dict.fromkeys(WEEK, 20)
    for row in rules.values():
        assert_daily_period(row)
        assert "常规开放时间展开" in row["planning_note"]
    selected = {place_id: row for (place_id, day), row in rules.items() if day == "2026-11-21"}
    longting = selected["pl_wb_000004"]
    assert longting["closes_at"] == "2026-11-21T21:30:00+08:00"
    assert "22:30" in longting["raw_text"]
    assert longting["last_entry_at"] is None
    for place_id in ("pl_wb_000006", "pl_wb_000009"):
        assert selected[place_id]["closes_at"] == "2026-11-21T18:00:00+08:00"
    temple = selected["pl_wb_000012"]
    assert temple["closes_at"] == "2026-11-21T18:00:00+08:00"
    assert temple["last_entry_at"] == "2026-11-21T17:45:00+08:00"
    shrine = selected["pl_wb_000008"]
    assert shrine["opens_at"] == "2026-11-21T07:30:00+08:00"
    assert shrine["closes_at"] == "2026-11-21T17:30:00+08:00"
    market = selected["pl_wb_000015"]
    assert market["closes_at"] == "2026-11-22T02:00:00+08:00"
    assert market["ticket_required"] is False


def test_show_week_excludes_maintenance_and_keeps_history_separate(records):
    current = Counter()
    maintenance_show = Counter()
    history = []
    for row in records["show_session"]:
        day = row["business_date"]
        assert row["starts_at"].startswith(day)
        if row["session_id"].startswith("show_weeksample_"):
            assert day in HISTORICAL_WEEK
            local_date = date.fromisoformat(day)
            assert row["effective_from"] == f"{local_date}T00:00:00+08:00"
            assert row["effective_to"] == max(f"{local_date + timedelta(days=1)}T00:00:00+08:00", row["ends_at"])
            history.append(row)
            continue
        assert_daily_period(row)
        assert day in WEEK
        assert row["program_id"] != "prg_wb_000009"
        assert row["ends_at"] is None
        assert "每日节目单展开" in row["planning_note"]
        if row["stage_place_id"] is None:
            assert "丹凤门至骕骦千里沿途" in row["planning_note"]
        current[day] += 1
        if row["program_id"] == "prg_hist_qms_program_001":
            maintenance_show[day] += 1
    assert len(history) == 23
    assert {row["business_date"] for row in history} == HISTORICAL_WEEK
    assert current == {day: 447 if day == "2026-11-23" else 455 for day in WEEK}
    assert maintenance_show == {day: 8 for day in WEEK - {"2026-11-23"}}
