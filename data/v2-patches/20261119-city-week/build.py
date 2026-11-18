import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
FIRST = date(2026, 11, 19)
AFTER = date(2026, 11, 26)
DAY = timedelta(days=1)
QMS = "pl_wb_000001"
BATCHES = {
    "garden": "清明上河园补采", "second": "汴梁游记_继续补采",
    "third": "汴梁游记_第三批补采", "fourth": "汴梁游记_第四批常规开放与票价",
    "scope": "汴梁游记_主城区补采清单", "history": "汴梁游记_七天演出样本",
}
OPEN_NOTE = "按景区公布的常规开放时间展开（资料观察于 2026-11-18），出发前请再核实。"
SHOW_NOTE = "按清园官网 2026-11-18 更新的每日节目单展开，出发前请以景区当日公示为准。"
SCHEDULE_SOURCE = "src_b4_20261118_qms_program"

# Each selection refers to the November evidence. The generator does not infer hours from prose.
HOURS = {
    "pl_wb_000001": ("09:00", "22:00", "21:00", None, "17:30 为夜游开始，21:00 末入来自高德。"),
    "pl_wb_000002": ("08:00", "23:00", "21:00", None, "取 5 月 6 日至 12 月 31 日口径，周末以现场为准。"),
    "pl_wb_000003": ("07:30", "18:30", "17:30", None, "冬季旧口径与现有日夜总时段并存，保守取 18:30。17:30 是日票截止，17:00 是夜票开售。"),
    "pl_wb_000004": ("08:00", "21:30", None, None, "取较早闭园 21:30。另一来源 22:00 停止检票晚于所取闭园时刻，末入留空。"),
    "pl_wb_000005": ("08:00", "17:30", "17:00", None, "来源未给季节切换日期，取各季时段交集。"),
    "pl_wb_000006": ("08:30", "18:00", None, None, "取景区公告 18:00 闭园。公告 17:30 为停售，另一来源 20:30 入园截止晚于所取闭园时刻，末入留空。"),
    "pl_wb_000007": ("08:00", "18:00", None, None, "取常规时段。夜游及其他延长时段适用日期待确认。"),
    "pl_wb_000008": ("07:30", "17:30", "17:30", None, "夏冬切换日期未列，取两季时段交集。"),
    "pl_wb_000009": ("08:00", "18:00", None, None, "取较早闭园 18:00。另有 21:00 停售、21:30 末入，晚于所取闭园时刻，末入留空。"),
    "pl_wb_000010": ("08:30", "21:30", "21:30", None, "夏冬切换日期未列，取两季时段交集。入口时段为独立口径。"),
    "pl_wb_000011": ("09:00", "16:00", None, None, "取去哪儿与携程时段的交集。17:30 末入晚于所取闭园时刻，末入留空。"),
    "pl_wb_000012": ("08:30", "18:00", "17:45", None, "取 9–11 月时段。末入取地图的 17:45，携程秋季 18:45 晚于闭园。"),
    "pl_wb_000013": ("10:00", "22:00", None, False, "地图给的是街区时段，媒体报道的摊位约 18:30 开张另记。"),
    "pl_wb_000014": ("09:30", "24:00", None, False, "两个目录条目共用同一地图 POI，摊主各自营业。"),
    "pl_wb_000015": ("18:30", "02:00", None, False, "闭市在次日。"),
    "pl_wb_000016": ("10:00", "23:00", "23:00", False, "街区开放时段，餐饮店及单独收费的体验各按其规则。"),
    "place_shudianjie_night_market": ("17:30", "02:00", None, False, "地图没有统一时段，夜市采用游客记录的参考时段。北书店街通行全天开放。"),
    "yuwangtai": ("08:00", "17:00", "16:30", None, "区政府转载旧常规限流公告与地图口径并存，按较窄时段保留参考。"),
    "liushaoqi": ("08:00", "17:30", None, None, "夏冬切换日期未列，取两季时段交集。身份证及预约方式待馆方确认。"),
    "huangsongdaguan": ("00:00", "24:00", None, False, "园区地图时段。美术馆和店铺各自安排。"),
}
WEEKLY_CLOSURES = {}
EXTRA_HOUR_SOURCES = {
    "pl_wb_000011": ("guild_hours_alt",),
    "pl_wb_000012": ("map_pl_wb_000012",),
}
PROGRAM_ALIASES = {
    "凤舞九天（三期游乐火凤凰）": "凤舞九天（三期火凤凰）",
    "骕骦千里（三期游乐旋转木马）": "骕骦千里（三期旋转木马）",
    "花灯初上（三期游乐逍遥花灯）": "花灯初上（三期逍遥花灯）",
    "神舟出海（三期游乐海盗船）": "神舟出海（三期海盗船）",
    "龙腾鼓舞（三期游乐过山车）": "龙腾鼓舞（三期过山车）",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def candidate(batch, kind):
    path = batch / "candidate" / f"{kind}.json"
    if not path.is_file():
        return []
    rows = read_json(path)
    return rows["records"] if isinstance(rows, dict) else rows


def payload(row):
    return row.get("payload", row)


def stable_id(prefix, *fields):
    data = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return f"{prefix}_d1_{hashlib.sha256(data.encode()).hexdigest()[:20]}"


def at(day, clock="00:00"):
    if clock == "24:00":
        day, clock = day + DAY, "00:00"
    return datetime.fromisoformat(f"{day}T{clock}:00").replace(tzinfo=ZONE)


def period(start, end):
    return {"effective_from": at(start).isoformat(), "effective_to": at(end).isoformat()}


def fact(row, **updates):
    return {**row, "planning_status": "reference", "validation_status": "unverified", "is_demo": False,
            **updates}


def observed(source):
    return source.get("collected_at") or source["observed_at"]


def load_sources(batches, scope):
    sources = {row["source_id"]: row for batch in batches.values()
               for row in candidate(batch, "source")}
    prefix = "src_b4_20261118_"
    manifest = read_json(batches["fourth"] / "reference/evidence_manifest.json")
    map_rows = read_json(batches["second"] / "review/amap_scenic_results.json")
    map_row = next(row for row in map_rows if row["place_id"] == "pl_wb_000012" and row["pois"])
    poi = map_row["pois"][0]
    manifest.append({"source_id": prefix + "map_pl_wb_000012", "title": "高德景区资料 延庆观",
                     "url": f"https://www.amap.com/place/{poi['id']}", "note": poi["business"]["opentime_week"],
                     "path": f"../{batches['second'].name}/{map_row['raw_path']}", "sha256": map_row["sha256"],
                     "observed_at": map_row["collected_at"]})
    guild = next(row for row in scope["active_places"] if row["id"] == "pl_wb_000011")
    manifest.append({"source_id": prefix + "guild_hours_alt", "title": "携程山陕甘会馆营业参考",
                     "url": next(url for url in guild["hours_sources"] if "ctrip.com" in url),
                     "note": "；".join(guild["additional_hours_observations"]),
                     "path": f"../{batches['scope'].name}/scope-review.json",
                     "sha256": hashlib.sha256((batches["scope"] / "scope-review.json").read_bytes()).hexdigest(),
                     "observed_at": scope["reviewed_at"]})
    evidence = {row["source_id"].removeprefix(prefix): row for row in manifest}
    for row in manifest:
        source_id = row["source_id"]
        if source_id in sources:
            continue
        sources[source_id] = {
            "source_id": source_id, "name": row["title"], "source_type": "public_web", "url": row["url"],
            "collected_at": row["observed_at"], "observed_at": row["observed_at"],
            "locator": f"{batches['fourth'].name}/{row['path']}（SHA-256 {row['sha256']}）",
            "rights_status": "internal_only", "business_status": "active",
        }
    return sources, evidence


def opening_rules(batches, active, sources, evidence):
    reviews = {row["place_id"]: row for row in read_json(batches["fourth"] / "review/常规开放与票价.json")}
    aliases = defaultdict(list)
    supplemental = defaultdict(list)
    for batch_key in ("garden", "second", "third", "fourth"):
        for row in candidate(batches[batch_key], "opening_rule"):
            if row["place_id"] in active and row.get("raw_text"):
                supplemental[row["place_id"]].append(row)
    for place in active.values():
        if place["relationship"] is not None:
            aliases[place["relationship"]["place_id"]].append(place["id"])
    if set(HOURS) != set(active) - {alias for group in aliases.values() for alias in group}:
        raise ValueError("The reviewed opening selections no longer match the 20 destinations")
    for place_id, (opens, closes, last_entry, ticket, rationale) in HOURS.items():
        related = [place_id, *aliases[place_id]]
        keys = dict.fromkeys(key.replace(":", "_") for identity in related
                             for key in reviews[identity]["开放来源"].split(","))
        keys.update(dict.fromkeys(EXTRA_HOUR_SOURCES.get(place_id, ())))
        citations = [evidence[key] for key in keys]
        extra = [row for identity in related for row in supplemental[identity]]
        source_ids = {row["source_id"] for row in citations}
        source_ids.update(key for row in extra for key in row["source_ids"])
        raw = [f"{active[identity]['name']}：{reviews[identity]['开放参考']}。"
               for identity in related]
        raw += [text for identity in related for text in active[identity]["additional_hours_observations"]]
        raw += [f"{row['title']}（{row['url']}）：{row['note']}" for row in citations]
        raw += [f"{'、'.join(sources[key]['name'] for key in row['source_ids'])}：{row['raw_text']}" for row in extra]
        raw += [rationale]
        for day in days():
            closed = day.weekday() in WEEKLY_CLOSURES.get(place_id, ())
            close_day = day + DAY if closes < opens else day
            yield fact(
                {**period(day, day + DAY), "rule_id": stable_id("open", place_id, str(day)),
                 "place_id": place_id, "business_date": str(day),
                 "opens_at": None if closed else at(day, opens).isoformat(),
                 "closes_at": None if closed else at(close_day, closes).isoformat(),
                 "last_entry_at": at(day, last_entry).isoformat() if last_entry and not closed else None,
                 "ticket_required": ticket, "raw_text": "\n".join(dict.fromkeys(raw + (["当日为每周固定闭馆日。"] if closed else []))),
                 "observed_at": max((observed(sources[key]) for key in source_ids), key=datetime.fromisoformat),
                 "source_ids": sorted(source_ids), "rights_status": "internal_only", "planning_note": OPEN_NOTE,
                 "business_status": "closed" if closed else "unknown"},
            )


def days():
    return (FIRST + offset * DAY for offset in range((AFTER - FIRST).days))


def normalized(name):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", name)).replace("•", "·")


def choose_program(name, stage, programs, duplicates):
    key = normalized(PROGRAM_ALIASES.get(name, name))
    matches = [row for row in programs if normalized(row["name"]) == key]
    if not matches:
        return None
    ranked = sorted(matches, key=lambda row: (
        normalized(row.get("stage_name") or "") != normalized(stage),
        row["program_id"] not in duplicates.get(key, ()), row["program_id"],
    ))
    return ranked[0]["program_id"]


def choose_stage(name, places):
    matches = [row for row in places if normalized(row["name"]) == normalized(name)]
    if not matches:
        return None
    return min(matches, key=lambda row: (row["place_type"] != "stage", row["place_id"]))["place_id"]


def durations(batches):
    result = defaultdict(set)
    for row in read_json(batches["garden"] / "review/durations_and_conditions.json"):
        if row.get("duration_min") and not row.get("business_date"):
            result[normalized(row["program_name"])].add((row["duration_min"], row["source_url"]))
    for row in read_csv(batches["second"] / "review/节目时长参考_无当日场次.csv"):
        if row["place_id"] == QMS and row["exact_duration_min"] and not row["business_date"]:
            result[normalized(row["program_name"])].add((int(row["exact_duration_min"]), row["source_url"]))
    return result


def shows(batches, snapshot, all_sources, output):
    source = all_sources[SCHEDULE_SOURCE]
    official = read_csv(batches["fourth"] / "review/清园官网节目单_20261118版.csv")
    mapping = read_csv(batches["second"] / "review/154条节目归属与重复映射.csv")
    duplicates = {normalized(row["name"]): json.loads(row["existing_same_name_program_ids"])
                  for row in mapping if row["proposed_place_id"] == QMS}
    programs = [row for row in snapshot["programs"] if row["place_id"] == QMS and row["publish_status"] == "published"]
    places = [row for row in snapshot["places"] if row["parent_place_id"] == QMS and row["publish_status"] == "published"]
    duration_rows = durations(batches)
    sources_by_url = {row.get("url"): key for key, row in sorted(all_sources.items())}
    mapping_rows = []
    for row in official:
        name, stage = row["program"], row["stage"]
        if row["page_updated"] != "2026-11-18" or row["source_url"] != source["url"]:
            raise ValueError(f"Unexpected edition of the Qingming schedule: {name}")
        program_id = choose_program(name, stage, programs, duplicates)
        stage_id = choose_stage(stage, places)
        clocks = row["clock_tokens"].split(",") if row["clock_tokens"] else []
        match = "沿用" if program_id else "新建"
        if not clocks or "以景区公示为准" in row["source_time_text"]:
            mapping_rows.append((name, program_id or "—", stage, stage_id or "—", "等当日公示"))
            continue
        if not program_id:
            program_id = stable_id("program", QMS, name)
            output["program"].append(fact({
                "program_id": program_id, "place_id": QMS, "name": name, "stage_name": stage,
                "schedule_text": row["source_time_text"], "source_ids": [SCHEDULE_SOURCE],
                "rights_status": source["rights_status"], "observed_at": observed(source),
                "business_status": "unknown", "planning_note": SHOW_NOTE, **period(FIRST, AFTER),
            }))
        durations_for_show = duration_rows[normalized(name)]
        minutes = {value for value, _ in durations_for_show}
        length = next(iter(minutes)) if len(minutes) == 1 else None
        source_ids = [SCHEDULE_SOURCE, *sorted({sources_by_url[url] for _, url in durations_for_show})] if length else [SCHEDULE_SOURCE]
        maintenance = re.search(r"(?:每)?周([一二三四五六日天])(?:检修|停演)", name)
        skip_weekday = "一二三四五六日天".index(maintenance[1]) % 7 if maintenance else None
        mapping_rows.append((name, program_id, stage, stage_id or "—", match))
        for day in days():
            if day.weekday() == skip_weekday:
                continue
            for clock in dict.fromkeys(clocks):
                starts = at(day, clock)
                ends = starts + timedelta(minutes=length) if length else None
                note = SHOW_NOTE if stage_id else f"{SHOW_NOTE} 原舞台：{stage}。"
                output["show_session"].append(fact({
                    "session_id": stable_id("show", program_id, stage, starts.isoformat()),
                    "program_id": program_id, "stage_place_id": stage_id, "business_date": str(day),
                    "starts_at": starts.isoformat(), "ends_at": ends.isoformat() if ends else None,
                    "source_ids": source_ids, "rights_status": source["rights_status"],
                    "observed_at": observed(source), "business_status": "unknown", "planning_note": note,
                    **period(day, day + DAY),
                }))
    return mapping_rows


def import_business_facts(batches, active, scope, output):
    second, third, fourth = (batches[key] for key in ("second", "third", "fourth"))
    permitted_vendors = {row["id"] for row in scope["vendors"] if row["scope_status"] == "urban_map_candidate"}
    aliases = {food_id for row in read_csv(second / "review/菜品重复与别名待确认.csv")
               for food_id in json.loads(row["food_ids"])}
    products = {row["ticket_product_id"]: row for batch in (second, fourth)
                for row in candidate(batch, "ticket_product") if row["place_id"] in active}
    for row in products.values():
        output["ticket_product"].append(fact(row, **period(FIRST, AFTER)))
    for batch in (second, fourth):
        for row in candidate(batch, "price_rule"):
            product = products.get(row["object_id"])
            if product is None or product["place_id"] == "pl_wb_000012":
                continue
            updates = period(datetime.fromisoformat(row["observed_at"]).astimezone(ZONE).date(), AFTER)
            if row["object_id"] == "tkt_b4_pl_wb_000009_adult":
                updates.update(amount_minor=3600, planning_note="第三方在售报价 36 元起。划线门市价 40 元，仅供比对。")
            if row["object_id"] == "tkt_b4_yuwangtai_general":
                updates.update(raw_text="开封文广旅局名单注明禹王台公园已免费开放。携程亦列免费开放、07:30–17:30。")
            output["price_rule"].append(fact(row, **updates))
        for row in candidate(batch, "ticket_coverage"):
            if row["ticket_product_id"] in products and row["covered_type"] == "place" and row["covered_id"] in active:
                output["ticket_coverage"].append(row)
    for batch in (second, third):
        for row in candidate(batch, "vendor"):
            data = payload(row)
            if data["vendor_id"] in permitted_vendors:
                output["vendor"].append({**row, "payload": fact(data, **period(FIRST, AFTER))})
        for row in candidate(batch, "food_supply"):
            if row["vendor_id"] in permitted_vendors and row["food_id"] not in aliases:
                output["food_supply"].append(fact(row, **period(FIRST, AFTER)))


def write_json(path, records):
    path.write_text(json.dumps({"format": "review-bundle/v2", "records": records}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def build(input_dir, output_dir):
    batches = {key: input_dir / f"{name}_20261118" for key, name in BATCHES.items()}
    scope = read_json(batches["scope"] / "scope-review.json")
    snapshot = read_json(batches["second"] / "reference/public_catalog_snapshot.json")
    active = {row["id"]: row for row in scope["active_places"]}
    sources, evidence = load_sources(batches, scope)
    output = defaultdict(list)
    output["opening_rule"].extend(opening_rules(batches, active, sources, evidence))
    show_mapping = shows(batches, snapshot, sources, output)
    import_business_facts(batches, active, scope, output)
    historical = {kind: candidate(batches["history"], kind) for kind in ("place", "source", "show_session")}
    for kind, rows in historical.items():
        output[kind].extend(rows)
    history_source_ids = {row["source_id"] for row in historical["source"]}
    used_sources = {source_id for rows in output.values() for row in rows
                    for source_id in payload(row).get("source_ids", ())}
    output["source"].extend(fact(sources[key], observed_at=observed(sources[key]))
                            for key in sorted(used_sources - history_source_ids))
    output_dir.mkdir(parents=True, exist_ok=True)
    for kind, rows in sorted(output.items()):
        if rows:
            write_json(output_dir / f"{kind}.json", rows)
    print("Records:", {kind: len(rows) for kind, rows in sorted(output.items())})
    print("Show mapping:", dict(Counter(row[-1] for row in show_mapping)))
    print("Unmapped stages:", sorted({row[2] for row in show_mapping if row[3] == "—"}))
    return show_mapping


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the Kaifeng demonstration week data bundle")
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    build(args.input_dir, args.output_dir)
