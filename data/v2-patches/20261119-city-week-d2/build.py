import argparse
import csv
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo


PACKAGE = Path(__file__).resolve().parent
D1 = PACKAGE.with_name("20261119-city-week")
SECOND_BATCH = "汴梁游记_继续补采_20261118"
SCOPE_BATCH = "汴梁游记_主城区补采清单_20261118"
ZONE = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
WEEK = tuple(date(2026, 11, day) for day in range(19, 26))
OLD_FIRST = date(2026, 10, 25)
OLD_LAST = date(2026, 11, 14)
MEAL_NOTE = "按门店公布的常规营业时间展开（资料观察于 2026-11-18），出发前请再核实。"
TIME_PAIR = r"([0-9]{1,2}:[0-9]{2})\s*[-–—~至]\s*([0-9]{1,2}:[0-9]{2})"
CLOCKS = re.compile(TIME_PAIR)
REGULAR_WEEK = re.compile(rf"^周一至周日\s+({TIME_PAIR}(?:\s*[,，、；;]\s*{TIME_PAIR})*)")
REFERENCE = {"planning_status": "reference", "validation_status": "unverified",
             "rights_status": "internal_only", "business_status": "unknown", "is_demo": False}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def records(kind):
    return read_json(D1 / f"{kind}.json")["records"]


def excerpt(text):
    return {"excerpt": text, "sha256": sha256(text.encode()).hexdigest()}


def minutes(clock):
    if clock == "24:00":
        return 24 * 60
    hour, minute = map(int, clock.split(":"))
    clock_time = time(hour, minute)
    return 60 * clock_time.hour + clock_time.minute


def windows(text):
    result = set()
    for opens, closes in CLOCKS.findall(text or ""):
        start, end = minutes(opens), minutes(closes)
        if start >= 24 * 60 or start == end:
            raise ValueError(f"Invalid opening window: {opens}–{closes}")
        result.add((start, end if end > start else end + 24 * 60))
    return sorted(result)


def intersection(current, reference):
    return sorted({(max(start, other_start), min(end, other_end))
                   for start, end in current for other_start, other_end in reference
                   if max(start, other_start) < min(end, other_end)})


def old_windows(rows):
    by_date = defaultdict(set)
    ids = []
    for row in rows:
        if row["publish_status"] != "published" or not row.get("business_date"):
            continue
        day = date.fromisoformat(row["business_date"])
        if not OLD_FIRST <= day <= OLD_LAST:
            continue
        if row["business_status"] != "active" or not (row["opens_at"] and row["closes_at"]):
            return [], []
        start, end = (datetime.fromisoformat(row[key]).astimezone(ZONE) for key in ("opens_at", "closes_at"))
        midnight = datetime.combine(day, time.min, ZONE)
        by_date[day].add(tuple(int((value - midnight).total_seconds() / 60) for value in (start, end)))
        ids.append(row["rule_id"])
    schedules = {tuple(sorted(spans)) for spans in by_date.values()}
    if len(by_date) < 7 or len(schedules) != 1:
        return [], []
    return list(schedules.pop()), sorted(ids)


def clock(minute):
    return f"{minute // 60:02}:{minute % 60:02}"


def midnight(day):
    return datetime.combine(day, time.min, ZONE)


def vendor_schedule(map_row, old_vendor, old_rules):
    weekly_text = map_row["weekly_hours"]
    week = REGULAR_WEEK.match(weekly_text)
    current = windows(week[1]) if week else []
    if weekly_text and not week:
        raise ValueError(f"Review non-daily map hours for {map_row['vendor_id']}: {weekly_text}")
    today = windows(map_row["today_hours"])
    old_text = old_vendor.get("business_hours_text")
    historic, ids = old_windows(old_rules)
    candidates = [spans for spans in (current, historic, windows(old_text)) if spans]
    if not candidates:
        return [], "", []
    selected, *others = candidates
    for spans in [*others, today] if today else others:
        selected = intersection(selected, spans)
    raw = [f"高德周营业原文：{weekly_text}" if weekly_text else None,
           f"高德 11 月 18 日当日字段：{map_row['today_hours']}" if today else None,
           f"门店原营业文字：{old_text}" if old_text else None]
    if historic:
        hours = "、".join(f"{clock(start)}–{clock(end)}" for start, end in historic)
        raw.append(f"依据既有逐日记录归纳：{hours}（{len(ids)} 条，记录 ID 见证据）")
    if len(selected) > 1:
        raw.append("门店分段营业。本包每日仅写一个时段，优先用覆盖 11:30–13:30 最多的一段。")
    return selected, "\n".join(filter(None, raw)), ids


def lunch_window(spans):
    return max(spans, key=lambda span: (min(span[1], 810) - max(span[0], 690), -span[0]))


def vendor_records(outputs, d1_sources):
    batch = outputs / SECOND_BATCH
    allowed = {row["id"] for row in read_json(outputs / SCOPE_BATCH / "scope-review.json")["vendors"]
               if row["scope_status"] == "urban_map_candidate"}
    snapshot = read_json(batch / "reference/public_catalog_snapshot.json")
    old_vendors = {row["vendor_id"]: row for row in snapshot["vendors"]}
    old_rules = defaultdict(list)
    for row in snapshot["opening_rules"]:
        old_rules[row["place_id"]].append(row)
    with (batch / "review/32家门店补采与身份核对.csv").open(encoding="utf-8-sig", newline="") as handle:
        map_rows = {row["vendor_id"]: row for row in csv.DictReader(handle)}
    opening_records, sources, evidence_rows, missing = [], [], [], []
    for entry in records("vendor"):
        vendor = entry["payload"]
        vendor_id, place_id = vendor["vendor_id"], vendor["place_id"]
        if vendor_id not in allowed:
            continue
        map_row = map_rows[vendor_id]
        map_source, = (d1_sources[key] for key in vendor["source_ids"] if d1_sources[key]["source_type"] == "map_api")
        if (map_row["match_status"] != "matched_candidate" or map_row["place_id"] != place_id
                or not map_row["sha256"] or map_row["sha256"] not in map_source["locator"]):
            raise ValueError(f"D1 map evidence does not match vendor {vendor_id}")
        spans, raw, old_ids = vendor_schedule(map_row, old_vendors[vendor_id], old_rules[place_id])
        if not spans:
            missing.append(map_row["name"])
            continue
        collected_at = map_source["collected_at"]
        source_id = f"src_d2_hours_{vendor_id}"
        evidence = {"source_id": source_id, "vendor_id": vendor_id, "place_id": place_id,
                    "url": map_source["url"], "collected_at": collected_at, "poi_id": map_row["amap_poi_id"],
                    "map_raw_path": map_row["raw_path"], "map_raw_sha256": map_row["sha256"],
                    "existing_opening_rule_ids": old_ids, **excerpt(raw)}
        evidence_rows.append(evidence)
        sources.append({**REFERENCE, "source_id": source_id, "name": f"营业时段比对：{map_row['name']}",
                        "source_type": "other", "url": evidence["url"], "collected_at": collected_at,
                        "observed_at": collected_at,
                        "locator": f"evidence/vendor_hours.json#{source_id}; SHA256={evidence['sha256']}"})
        start, end = lunch_window(spans)
        for day in WEEK:
            lower = midnight(day)
            closes = lower + timedelta(minutes=end)
            opening_records.append({**REFERENCE, "rule_id": f"open_d2_{place_id}_{day}", "place_id": place_id,
                                    "business_date": str(day), "opens_at": (lower + timedelta(minutes=start)).isoformat(),
                                    "closes_at": closes.isoformat(), "effective_from": lower.isoformat(),
                                    "effective_to": max(lower + DAY, closes).isoformat(),
                                    "observed_at": collected_at, "source_ids": [map_source["source_id"], source_id],
                                    "raw_text": raw, "planning_note": MEAL_NOTE})
    return opening_records, sources, evidence_rows, missing


def program_records():
    evidence_rows = [dict(row, **excerpt(row["excerpt"]))
                     for row in read_json(PACKAGE / "evidence/program_excerpts.json")]
    durations = {}
    sources = []
    for row in evidence_rows:
        if row.get("duration_minutes"):
            durations[row["program_id"]] = row
        if row.get("source_id"):
            sources.append({**REFERENCE, "source_id": row["source_id"], "name": row["title"],
                            "source_type": row["source_type"], "url": row["url"], "publisher": row["publisher"],
                            "collected_at": row["collected_at"], "observed_at": row["collected_at"],
                            "locator": f"evidence/program_evidence.json#{row['source_id']}; SHA256={row['sha256']}"})
    updates = []
    for row in records("show_session"):
        evidence = durations.get(row["program_id"])
        if evidence is None or date.fromisoformat(row["business_date"]) not in WEEK or row["ends_at"] is not None:
            continue
        end = datetime.fromisoformat(row["starts_at"]) + timedelta(minutes=evidence["duration_minutes"])
        payload = {**row, "ends_at": end.isoformat(),
                   "source_ids": [*row["source_ids"], evidence["source_id"]],
                   "planning_note": f"{row['planning_note']} 时长依据：{evidence['excerpt']}。按单场参考时长估算。"}
        updates.append({"operation": "update", "base_revision": 1, "payload": payload})
    if {row["payload"]["program_id"] for row in updates} != durations.keys():
        raise ValueError("Selected duration evidence does not match the D1 week")
    return updates, sources, evidence_rows


def build(outputs, target):
    if target.resolve() == D1.resolve():
        raise ValueError("Use a separate output directory for D2")
    d1_sources = {row["source_id"]: row for row in records("source")}
    opening, vendor_sources, vendor_evidence, missing = vendor_records(outputs, d1_sources)
    shows, program_sources, program_evidence = program_records()
    evidence = target / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    for kind, rows in (("opening_rule", opening), ("show_session", shows),
                       ("source", vendor_sources + program_sources)):
        write_json(target / f"{kind}.json", {"format": "review-bundle/v2", "records": rows})
    write_json(evidence / "vendor_hours.json", vendor_evidence)
    write_json(evidence / "program_evidence.json", program_evidence)
    print(f"Vendors: {len(vendor_sources)}; opening rules: {len(opening)}; no usable basis: {missing}")
    print("Show sessions:", dict(Counter(row["payload"]["program_id"] for row in shows)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the D2 demonstration-week maintenance patch")
    parser.add_argument("outputs", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    build(args.outputs, args.target)
