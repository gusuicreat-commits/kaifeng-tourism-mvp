import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo


HERE = Path(__file__).resolve().parent
SHANGHAI = ZoneInfo("Asia/Shanghai")
VALID_FROM = "2026-11-18"
NOTE = "按常规营业时间，出发前请再核实。未逐日核实。"
SEASONS = (
    ("03-01", "05-31", "18:00", "17:45"),
    ("06-01", "08-31", "18:30", "18:15"),
    ("09-01", "11-30", "18:00", "17:45"),
    ("12-01", "02-29", "17:30", "17:15"),
)
HISTORICAL = {
    "huangjia_daliang": ("10:00", "22:00"),
    "place_huangjia_zhongshanlu": ("10:00", "21:00"),
}


def local_day_time(timestamp, business_date):
    if timestamp is None:
        return None, False
    local = datetime.fromisoformat(timestamp).astimezone(SHANGHAI)
    return local.strftime("%H:%M"), local.date().isoformat() > business_date


def to_regular(row):
    day = row["business_date"]
    opens, _ = local_day_time(row["opens_at"], day)
    closes, closes_next_day = local_day_time(row["closes_at"], day)
    last, last_next_day = local_day_time(row.get("last_entry_at"), day)
    payload = {field: row.get(field) for field in ("place_id", "ticket_required", "ticket_scope",
               "raw_text", "observed_at", "source_ids", "rights_status", "planning_status", "validation_status", "business_status")}
    return {**payload, "regular_rule_id": f"regular_20261118_{row['place_id']}", "valid_from": VALID_FROM,
            "valid_to": None, "weekdays": [1, 2, 3, 4, 5, 6, 7], "opens_time": opens, "closes_time": closes,
            "reentry": row.get("reentry", "unknown"), "reservation": row.get("reservation", "unknown"),
            "last_entry_time": last, "closes_next_day": closes_next_day, "last_entry_next_day": last_next_day,
            "planning_note": NOTE, "is_demo": False}


def from_demo_week(directory):
    source = directory / "opening_rule.json"
    grouped = defaultdict(list)
    for row in json.loads(source.read_text())["records"]:
        grouped[row["place_id"]].append(row)
    for place_id, rows in sorted(grouped.items()):
        if {row["business_date"] for row in rows} != {f"2026-11-{day}" for day in range(19, 26)} or len(rows) != 7:
            raise ValueError(f"Unexpected dated coverage for {place_id}")
        regular = to_regular(min(rows, key=lambda row: row["business_date"]))
        fields = ("opens_time", "closes_time", "last_entry_time", "closes_next_day", "last_entry_next_day", "source_ids")
        for row in map(to_regular, rows):
            if any(row[field] != regular[field] for field in fields):
                raise ValueError(f"Inconsistent demo-week rules for {place_id}")
        if place_id != "pl_wb_000012":
            yield regular
            continue
        for start, end, close, last in SEASONS:
            yield {**regular, "regular_rule_id": f"{regular['regular_rule_id']}_{start}",
                   "season_start_md": start, "season_end_md": end, "closes_time": close, "last_entry_time": last,
                   "raw_text": regular["raw_text"].rsplit("\n", 1)[0] +
                   f"\n采用 {start} 至 {end} 的常规时段，关门 {close}，末入 {last}。"}


def build(output):
    records = []
    for name in ("20261119-city-week", "20261119-city-week-d2"):
        records.extend(from_demo_week(HERE.parent / name))
    for place_id, (opens, closes) in sorted(HISTORICAL.items()):
        records.append({"regular_rule_id": f"regular_20261118_{place_id}", "place_id": place_id,
                        "valid_from": "2026-10-31", "valid_to": None, "opens_time": opens, "closes_time": closes,
                        "raw_text": f"依据既有逐日记录归纳：2026-10-31 至 2026-11-14 连续 15 天均为 {opens}–{closes}。",
                        "source_ids": ["src_amap_poi_business"], "planning_status": "reference",
                        "validation_status": "unverified", "rights_status": "internal_only", "business_status": "unknown",
                        "planning_note": NOTE})
    output.write_text(json.dumps({"format": "review-bundle/v2", "records": records}, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=HERE / "regular_opening_rule.json")
    build(parser.parse_args().output)
