import gzip
import hashlib
import json

from scripts.catalog_files import PATCHES, ROUTE_DIR, read_json
from scripts.make_bundle import validate_directory, verify_archives
from scripts.source_routes import Registry


BUNDLE = PATCHES / "20261127-wansui-shows"
H5_SOURCE = "src_d33_wss_h5"
MAIN_SHOWS = {
    "prg_wb_000011": ("sdzz", "pl_hist_wss_map_13", "2", 30, ("11:00", "17:00")),
    "prg_wb_000010": ("dth", "pl_hist_wss_map_13", "2", 30, ("19:30", "21:00")),
    "prg_wb_000013": ("cbqs", "place:6b494a99c189ec0d5e0a2f3238a8edd4", "1", 20, ("11:00", "17:10", "19:45")),
}


def test_wansui_regular_slots_match_authorized_window_and_archives():
    records = validate_directory(BUNDLE)
    verify_archives(BUNDLE)
    manifest = read_json(BUNDLE / "raw/manifest.json")
    captures = read_json(BUNDLE / "evidence.json")["captures"]
    for capture in captures.values():
        payload = (BUNDLE / capture["path"]).read_bytes()
        original = gzip.decompress(payload) if capture["path"].endswith(".gz") else payload
        assert len(original) == capture["bytes"]
        assert hashlib.sha256(original).hexdigest() == capture["sha256_uncompressed"]
    assert set(capture["path"] for capture in captures.values()) == {entry["path"] for entry in manifest["entries"]}
    for zone, title in {"1": "西区", "2": "中区", "3": "东区"}.items():
        metadata = captures[f"wansui-zone-{zone}-metadata.json.gz"]
        response = json.loads(gzip.decompress((BUNDLE / metadata["path"]).read_bytes()))
        news = json.loads(response["data"][0])["siteNewsOutBO"]
        assert json.loads(news["newsTitle"])[0]["content"] == f"{title}节目单11.27"
        assert news["releaseTimeStr"] == "2026-11-27 08:50:00"
        assert captures[f"wansui-zone-{zone}-schedule-1.png"]["url"] in json.loads(news["newsContent"])[0]["content"]
    facts = {row["record_id"]: row for row in manifest["facts"]}
    regular_keys = set()
    for program, (abbr, stage, zone, minutes, clocks) in MAIN_SHOWS.items():
        for index, clock in enumerate(clocks, 1):
            record_id = f"regshow_d33_{abbr}_{index:03d}"
            key = "regular_show_session", record_id
            regular_keys.add(key)
            operation, _, value = records[key]
            assert operation == "create"
            assert (value["program_id"], value["stage_place_id"], value["duration_min"], value["starts_time"]) == (
                program, stage, minutes, clock,
            )
            assert (value["valid_from"], value["valid_to"], value["weekdays"]) == ("2026-11-27", "2026-12-10", list(range(1, 8)))
            assert value["source_id"] == H5_SOURCE
            assert value["source_ids"] == [H5_SOURCE, f"src_d33_wss_zone_{zone}"]
            assert "待定场不录" in value["planning_note"]
            assert ("需预约" in value["planning_note"]) == (zone == "2")
            assert set(facts[record_id]["paths"]) == {captures[f"wansui-zone-{zone}-{part}"]["path"]
                                                      for part in ("metadata.json.gz", "schedule-1.png")}
    assert regular_keys == {key for key in records if key[0] == "regular_show_session"}


def test_tokyo_import_is_one_channel_reference_without_price_or_other_dates():
    records = validate_directory(BUNDLE)
    assert {kind for kind, _ in records} == {"source", "show_session", "regular_show_session"}
    assert sum(kind == "source" for kind, _ in records) == 5
    assert sum(kind == "show_session" for kind, _ in records) == 1
    operation, _, value = records["show_session", "show_d33_djmh_20261130_1920"]
    assert operation == "create"
    assert value["program_id"] == "prg_wb_000009"
    assert (value["starts_at"], value["ends_at"]) == ("2026-11-30T19:20:00+08:00", "2026-11-30T20:30:00+08:00")
    assert (value["planning_status"], value["validation_status"], value["business_status"]) == ("reference", "unverified", "unknown")
    assert "不是景区公告" in value["planning_note"]
    capture = read_json(BUNDLE / "evidence.json")["captures"]["tokyo-2026-11-30-p1.json.gz"]
    channel = json.loads(gzip.decompress((BUNDLE / capture["path"]).read_bytes()))["data"]
    assert channel["useDate"] == value["business_date"] == "2026-11-30"
    tickets = [item for item in channel["priceList"] if item["canOrder"] and "非当日可售" not in item["ticketName"]]
    assert len(tickets) == 2
    assert all("19:20-20:30" in item["ticketName"] and item["bookingTagList"][0]["desc"] == "可订11月30日" for item in tickets)


def test_wansui_weekly_route_starts_at_h5_with_qr_and_phone_fallback():
    registry = Registry.model_validate(read_json(ROUTE_DIR / "routes.json"))
    by_id = {route.route_id: route for route in registry.routes}
    for program in MAIN_SHOWS:
        routes = [route for route in registry.routes if route.object.id == program and route.fact_type == "regular_session"]
        primary = min(routes, key=lambda route: route.priority)
        assert H5_SOURCE in primary.source_ids and primary.review == "weekly"
        assert "#/?id=16493" in primary.extraction.selector
        assert "先核对三张资讯标题的日期" in primary.extraction.format
        assert "不复用固定 CDN 图链" in primary.extraction.format
        fallback = by_id[primary.backup_route_ids[0]]
        assert "m.kf.bendibao.com" in fallback.address
        assert "0371-22628898" in fallback.extraction.format
