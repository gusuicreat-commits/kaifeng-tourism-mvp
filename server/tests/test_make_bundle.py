import pytest
from sqlalchemy import select

from bianliang.content.maintenance.imports import create_change_set
from bianliang.content.maintenance.service import publish, validate_change_set
from bianliang.content.models import ContentRevision
from scripts.catalog_files import PATCHES, bundle_records, read_json
from scripts.make_bundle import compare_publication, generate, validate_directory, verify_archives
from scripts.source_routes import Registry, default_route
from tests.conftest import run_command
from tests.planning_helpers import PlanningCatalog


@pytest.mark.parametrize("name,counts", [
    ("20261126-evening-segments", {"regular_opening_rule": 20, "source": 17}),
    ("20261126-ticket-prices", {"place": 28, "price_rule": 12, "source": 15}),
])
def test_rebuild_published_bundle_field_for_field(tmp_path, name, counts):
    original = PATCHES / name
    archive = read_json(original / "raw/manifest.json")
    entries = archive["sources"]
    if isinstance(entries, list):
        entries = {row["source_id"]: row for row in entries}
    paths = {key: row.get("path") or row.get("archive_path") for key, row in entries.items()}
    manifest = {"task": "d28_replay", "records": [], "sources": {}}
    expected = {}
    for _, kind, (operation, revision, object_id, payload) in bundle_records(original):
        expected[kind, object_id] = operation, revision, payload
        if kind == "source":
            manifest["sources"][object_id] = {"value": payload, "raw_file": paths[object_id]}
            continue
        if kind == "regular_opening_rule":
            fact = "opening"
            target = {"type": "place", "id": payload.get("place_id") or (
                "pl_wb_000006" if object_id.endswith("000006") else "pl_wb_000007")}
            raw_files = archive["rules"][object_id]["paths"]
        elif kind == "price_rule":
            fact = "admission"
            target = {"type": payload.get("object_type", "place"),
                      "id": payload.get("object_id", object_id.removeprefix("price_d11_"))}
            raw_files = [paths[source] for source in payload["source_ids"] if source in paths]
        else:
            fact = "admission"
            target = {"type": "place", "id": payload["place_id"]}
            raw_files = [paths[source] for source in payload["source_ids"] if source in paths]
        manifest["records"].append({"object": target, "fact": fact, "record_type": kind, "record_id": object_id,
                                   "operation": operation, "base_revision": revision, "value": payload,
                                   "sources": payload.get("source_ids", []),
                                   "raw_file": next((raw for raw in raw_files if (original / raw).is_file()), "raw/sale-observations.json")})
    output = tmp_path / name
    assert generate(manifest, original, output, Registry()) == counts
    assert validate_directory(output) == expected
    verify_archives(output)


def test_generated_yaml_can_publish_and_verify_without_service_calls(tmp_path, test_database, db_session):
    place_id = "d28-test-scenic"
    PlanningCatalog(db_session).place(place_id)
    raw = tmp_path / "raw.txt"
    raw.write_text("普通成人 35 元")
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        f"task: D28\nprefixes: {{price_rule: quote}}\nrecords:\n"
        f"- object: {{type: place, id: {place_id}}}\n  fact: admission\n  abbreviation: scenic\n"
        "  value: {amount_minor: 3500, currency: CNY, unit: person, audience: adult, planning_status: reference}\n"
        "  validity: {effective_to: 2026-12-11T23:59:00+08:00}\n  observed_at: 2026-11-27T09:00:00+08:00\n"
        "  source: https://example.test/ticket\n  raw_file: raw.txt\n  note: 普通成人渠道报价\n"
    )
    output = tmp_path / "bundle"
    run_command(["-m", "scripts.make_bundle", str(manifest), str(output)], test_database)
    generated = validate_directory(output)
    assert ("price_rule", "quote_d28_scenic_001") in generated
    source = generated["source", "src_d28_scenic_001"][2]
    assert source["validation_status"] == "unverified" and source["business_status"] == "unknown"
    records = [(kind, {"operation": operation, "base_revision": revision, "object_id": key, "payload": value})
               for (kind, key), (operation, revision, value) in generated.items()]
    change_set = create_change_set(db_session, records, title="D28 synthetic", source_note="")
    validate_change_set(db_session, change_set.change_set_id)
    assert change_set.status == "validated"
    publish(db_session, change_set.change_set_id)
    revision = db_session.scalar(select(ContentRevision).where(ContentRevision.change_set_id == change_set.change_set_id,
                                                              ContentRevision.object_type == "source"))
    revision.snapshot = {**revision.snapshot, "observed_at": "2026-11-27T01:00:00Z"}
    db_session.flush()
    verified = compare_publication(db_session, generated, change_set.change_set_id)
    assert verified["errors"] == [] and verified["timestamp_format_only"] == [("source", "src_d28_scenic_001")]
    revision.snapshot = {**revision.snapshot, "observed_at": "2026-11-27T01:01:00Z"}
    db_session.flush()
    assert compare_publication(db_session, generated, change_set.change_set_id)["errors"]
    archive = read_json(output / "raw/manifest.json")["entries"][0]
    assert archive["source_ids"] == ["src_d28_scenic_001"]
    (output / archive["path"]).write_text("改过的原文")
    with pytest.raises(ValueError, match="原文校验不通过"):
        verify_archives(output)


def test_generator_rejects_unstable_or_unrelated_sources_and_invalid_rows(tmp_path):
    address = "https://example.test/ticket?date={YYYY-MM-DD}"
    route = default_route(("place", "test-place", "admission"), address, {}, None, "景点")
    registry = Registry(routes=[route])
    raw = tmp_path / "sample.txt"
    raw.write_text("渠道参考")
    row = {"object": {"type": "place", "id": "test-place"}, "fact": "admission", "value": {"amount_minor": 1500},
           "source": route.route_id, "raw_file": raw.name, "observed_at": "2026-11-27T09:00:00+08:00"}
    bundle = tmp_path / "invalid"
    with pytest.raises(ValueError, match="模板"):
        generate({"task": "d28", "records": [row]}, tmp_path, bundle, registry)
    row["source"] = {"reference": route.route_id, "url": "https://example.test/ticket?date=2026-11-27"}
    row["value"]["amount_minor"] = "not-a-number"
    with pytest.raises(ValueError, match="amount_minor"):
        generate({"task": "d28", "records": [row]}, tmp_path, bundle, registry)
    assert not bundle.exists()


def test_regular_sessions_keep_primary_timetable_separate_from_duration_evidence(tmp_path):
    (tmp_path / "show.txt").write_text("10:00、17:00")
    (tmp_path / "duration.txt").write_text("约 30 分钟")
    row = {"object": {"type": "program", "id": "show"}, "fact": "regular_session", "abbreviation": "show",
           "sources": [{"reference": "official", "raw_file": "show.txt"},
                       {"reference": "guide", "raw_file": "duration.txt"}],
           "validity": {"valid_from": "2026-11-27", "valid_to": "2026-12-10"},
           "value": {"starts_time": "10:00", "duration_min": 30, "weekdays": list(range(1, 8))}}
    bundle = tmp_path / "bundle"
    assert generate({"task": "d29", "records": [row, {**row, "value": {**row["value"], "starts_time": "17:00"}}]},
                    tmp_path, bundle, Registry()) == {"regular_show_session": 2}
    records = validate_directory(bundle)
    assert list(records) == [("regular_show_session", f"regshow_d29_show_{index:03d}") for index in (1, 2)]
    payload = records["regular_show_session", "regshow_d29_show_001"][2]
    assert (payload["program_id"], payload["source_id"], payload["source_ids"]) == ("show", "official", ["official", "guide"])
    assert payload["valid_to"] == "2026-12-10" and "business_date" not in payload
    verify_archives(bundle)
    row["value"]["source_id"] = "old"
    with pytest.raises(ValueError, match="主来源"):
        generate({"task": "d29", "records": [row]}, tmp_path, tmp_path / "invalid", Registry())
