import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select

from bianliang.content import legacy_import as importer
from bianliang.content import models as m
from bianliang.db import Base
from tests.conftest import run_command


def table_counts(session):
    return {table.name: session.scalar(select(func.count()).select_from(table)) for table in Base.metadata.sorted_tables}


def test_dry_run_never_writes_postgres_or_sqlite(db_session, legacy_data, tmp_path):
    path, media, _ = legacy_data
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    report_path = tmp_path / "report.json"
    report = importer.import_legacy(path, media, report_path=report_path)
    assert report["mode"] == "dry_run"
    assert report["counts"]["place"]["imported"] == 8
    assert all(count == 0 for count in table_counts(db_session).values())
    assert json.loads(report_path.read_text()) == report
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_import_counts_unknowns_references_and_snapshots(db_session, legacy_data, imported_data):
    report = imported_data
    expected = {"source": 1, "place": 8, "entrance": 1, "highlight": 1, "facility": 1,
                "program": 2, "show_session": 3, "food": 1, "vendor": 1, "supply": 1, "open_rule": 2}
    for kind, count in expected.items():
        assert report["counts"][kind]["imported"] == count
        assert db_session.scalar(select(func.count()).select_from(importer.MODELS[kind])) == count
    assert report["counts"]["show_session"]["skipped"] == 2
    assert report["counts"]["show_session"]["reasons"] == {
        "missing_reference:program_id": 1, "missing_required_field:starts_at": 1}
    assert report["counts"]["supply"]["reasons"] == {"missing_reference:food_id": 1, "missing_reference:vendor_id": 1}
    assert db_session.get(m.Place, "orphan").parent_place_id is None
    assert db_session.get(m.Place, "orphan").unresolved_refs == {"parent_place_id": "missing_parent"}
    assert db_session.get(m.Program, "pr2").unresolved_refs == {"place_id": "missing_program_place"}
    assert db_session.get(m.ShowSession, "s_late").stage_place_id is None
    assert db_session.get(m.ShowSession, "s_late").unresolved_refs == {"stage_place_id": "missing_stage"}
    assert report["unresolved_refs"]["total"] == 3
    assert report["missing_sources"] == {"total": 1, "items": [
        {"kind": "place", "id": "orphan", "source_id": "missing_source"}]}
    rule = db_session.get(m.OpeningRule, "r1")
    assert (rule.reentry, rule.reservation, rule.ticket_required) == ("unknown", "unknown", None)
    vendor = db_session.get(m.Vendor, "v1")
    assert vendor.spiciness is None
    assert vendor.price_band_text == "unknown"
    assert vendor.business_hours_text == "10:00–20:00"
    place = db_session.get(m.Place, "p1")
    assert place.coordinate_system == "unknown"
    assert place.price_band_text == "unknown"
    assert place.verification_method is None and place.reviewer is None
    assert (place.latitude, place.longitude) == (0, 0)
    assert db_session.get(m.Place, "orphan").latitude is None
    assert db_session.get(m.Place, "child").parent_place_id == "p1"
    assert db_session.get(m.Place, "retired").superseded_by == "p1"
    assert db_session.get(m.Program, "pr1").business_status == "cancelled"
    assert (place.planning_status, place.validation_status, place.publish_status) == ("reference", "unverified", "published")
    assert db_session.get(m.Source, "src").revision == 3
    assert db_session.get(m.Source, "src").url is None
    snapshots = list(db_session.scalars(select(m.ContentRevision)))
    assert len(snapshots) == 28
    current = next(r for r in snapshots if r.object_type == "place" and r.object_id == "p1")
    original = next(r for r in legacy_data[2] if r["fact_id"] == "p1")
    assert current.snapshot == original
    assert current.origin == "legacy_import"
    assert {r.revision for r in snapshots if r.origin == "legacy_revision"} == {1, 2}
    assert all(r.object_type in importer.MODELS for r in snapshots)
    assert any(r.object_id == "s_missing_program" for r in snapshots)


@pytest.mark.parametrize("original,expected", [("GCJ02", "gcj02"), (" WgS84 ", "wgs84"),
    ("BD09", "unknown"), ("local_demo", "unknown"), ("unknown", "unknown"),
    ("UNKNOWN", "unknown"), (None, "unknown"), ("", "unknown"), (42, "unknown")])
def test_import_normalizes_coordinates_and_preserves_unknown_labels(db_session, legacy_data, original, expected):
    path, media, records = legacy_data
    record = next(row for row in records if row["fact_id"] == "p1")
    record["coordinate_system"] = original
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE city_facts SET record_json = ? WHERE kind = 'place' AND id = 'p1'",
                           (json.dumps(record),))
    report = importer.import_legacy(path, media, apply=True, session=db_session)
    place = db_session.get(m.Place, "p1")
    assert place.coordinate_system == expected
    assert (place.longitude, place.latitude) == (0, 0)
    assert (place.planning_status, place.validation_status) == ("reference", "unverified")
    unresolved = [item for item in report["unresolved_refs"]["items"] if item["field"] == "coordinate_system"]
    if expected == "unknown" and original not in (None, "unknown"):
        assert place.unresolved_refs["coordinate_system"] == original
        assert unresolved == [{"kind": "place", "id": "p1", "field": "coordinate_system", "value": original}]
    else:
        assert "coordinate_system" not in place.unresolved_refs and not unresolved
    snapshot = db_session.scalar(select(m.ContentRevision).where(
        m.ContentRevision.object_type == "place", m.ContentRevision.object_id == "p1"))
    assert snapshot.snapshot["coordinate_system"] == original


def test_catalog_media_and_route_graphs(db_session, imported_data):
    items = {r.item_id: r for r in db_session.scalars(select(m.CatalogItem))}
    assert len(items) == imported_data["catalog"]["generated"] == 7
    assert "place:retired" not in items
    assert "place:night" in items
    assert items["place:p1"].title == "测试园"
    assert len(items["place:p1"].summary) == 120
    assert items["food:f1"].summary is None
    assert items["vendor:v1"].title == "测试店"
    assert (items["place:p1"].legacy_object_kind, items["place:p1"].legacy_object_id) == ("scenic", "legacy_park")
    assert (items["food:f1"].legacy_object_kind, items["food:f1"].legacy_object_id) == ("food", "legacy_food")
    empty_metadata = dict.fromkeys((
        "caption", "description", "source", "source_page_url", "publisher", "author", "rights_status",
        "publication_status", "validation_status", "usage_scope", "notes", "order",
    ))
    assert items["place:p1"].media == [
        {**empty_metadata, "media_id": "m1", "kind": "image", "path": "/missing-image.jpg",
         "caption": "封面", "source": "测试来源"},
        {**empty_metadata, "media_id": "m2", "kind": "image", "path": "/another-missing.jpg"}]
    assert items["program:pr1"].media == [
        {**empty_metadata, "media_id": "m4", "kind": "video", "path": "/missing-video.mp4"}]
    assert imported_data["media"]["read"] == 4
    assert (imported_data["media"]["attached"], imported_data["media"]["unattached"]) == (3, 1)
    graphs = list(db_session.scalars(select(m.RouteGraph).order_by(m.RouteGraph.graph_id)))
    assert len(graphs) == 2 and all(g.is_simulated and g.is_demo for g in graphs)
    assert (graphs[0].name, graphs[0].place_id) == ("旧园名", "p1")
    assert (graphs[1].name, graphs[1].place_id) == ("unnamed", None)
    assert all(g.geojson == {"type": "FeatureCollection", "features": [], "custom": "retained"} for g in graphs)
    for model in (m.RouteNode, m.RouteEdge, m.TicketProduct, m.TicketCoverage, m.PriceRule):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    assert {"table": "observations", "reason": "simulated_crowd_not_imported"} in imported_data["not_imported"]


def test_apply_is_idempotent(db_session, legacy_data, imported_data):
    before = table_counts(db_session)
    path, media, _ = legacy_data
    report = importer.import_legacy(path, media, apply=True, session=db_session)
    assert report == imported_data
    assert table_counts(db_session) == before
    assert db_session.get(m.Place, "child").parent_place_id == "p1"
    assert db_session.get(m.Place, "retired").superseded_by == "p1"


@pytest.mark.parametrize("periods,expected,raw", [
    (["早餐", "午餐", "晚餐", "夜宵"], ["breakfast", "lunch", "dinner", "late_night"], []),
    (["breakfast", "lunch", "dinner", "late_night"], ["breakfast", "lunch", "dinner", "late_night"], []),
    (["午餐", "dinner", "brunch", "全天", "unknown", " brunch "], ["lunch", "dinner"],
     ["brunch", "全天", "unknown", " brunch "]),
    (["brunch", "brunch", ""], [], ["brunch", "brunch", ""]),
    ([], [], []),
    (None, [], []),
])
def test_import_normalizes_meal_periods_and_preserves_unknowns(db_session, legacy_data, tmp_path, client, periods, expected, raw):
    path, media, records = legacy_data
    record = next(row for row in records if row["fact_id"] == "v1")
    record["meal_periods"] = periods
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE city_facts SET record_json = ? WHERE kind = 'vendor' AND id = 'v1'",
                           (json.dumps(record),))
        connection.execute("INSERT INTO city_facts VALUES ('vendor', 'v2', 2, ?)",
                           (json.dumps({**record, "fact_id": "v2"}),))
    report_path = tmp_path / "meal-periods-report.json"
    dry_run = importer.import_legacy(path, media)
    report = importer.import_legacy(path, media, apply=True, session=db_session, report_path=report_path)
    assert report["unmapped_meal_periods"] == {period: count * 2 for period, count in Counter(raw).items()}
    assert dry_run["unmapped_meal_periods"] == report["unmapped_meal_periods"]
    assert json.loads(report_path.read_text())["unmapped_meal_periods"] == report["unmapped_meal_periods"]
    for identity in ("v1", "v2"):
        vendor = db_session.get(m.Vendor, identity)
        assert vendor.meal_periods == expected
        assert vendor.meal_periods_raw == raw
        snapshot = db_session.scalar(select(m.ContentRevision).where(
            m.ContentRevision.object_type == "vendor", m.ContentRevision.object_id == identity))
        assert snapshot.snapshot["meal_periods"] == periods
        response = client.get(f"/api/v2/catalog/vendor:{identity}")
        assert response.status_code == 200
        assert response.json()["meal_periods"] == expected
        assert response.json()["meal_periods_raw"] == raw
    repeated = importer.import_legacy(path, media, apply=True, session=db_session)
    assert repeated == report


def test_apply_rolls_back_every_table_on_failure(db_session, legacy_data, monkeypatch):
    path, media, _ = legacy_data
    original = importer.upsert_rows

    def fail_at_evidence(session, model, rows, immutable=False):
        if model is m.FactEvidence:
            raise RuntimeError("injected_import_failure")
        return original(session, model, rows, immutable)

    monkeypatch.setattr(importer, "upsert_rows", fail_at_evidence)
    with pytest.raises(RuntimeError, match="injected_import_failure"):
        importer.import_legacy(path, media, apply=True, session=db_session)
    assert all(count == 0 for count in table_counts(db_session).values())


def test_legacy_revision_collision_keeps_current_snapshot(db_session, legacy_data):
    path, media, records = legacy_data
    source = next(r for r in records if r["fact_id"] == "src")
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO city_fact_revisions VALUES (?,?,?,?,?)", (
            "source", "src", 3, json.dumps({**source, "name": "conflicting_snapshot"}), "2026-11-17T00:00:00+08:00"))
    report = importer.import_legacy(path, media, apply=True, session=db_session)
    revision = db_session.scalar(select(m.ContentRevision).where(
        m.ContentRevision.object_type == "source", m.ContentRevision.object_id == "src", m.ContentRevision.revision == 3))
    assert report["revisions"]["duplicates"] == 1
    assert revision.snapshot == source and revision.origin == "legacy_import"


def test_missing_optional_media_indexes_are_reported(legacy_data, tmp_path):
    path, _, _ = legacy_data
    report = importer.import_legacy(path, tmp_path / "no_media")
    assert len(report["media"]["missing_indexes"]) == 2
    assert report["media"]["attached"] == 0


def test_missing_sqlite_does_not_create_a_new_file(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        importer.import_legacy(missing, tmp_path)
    assert not missing.exists()


def test_cli_dry_run_apply_and_repeat(database_factory, legacy_data, tmp_path):
    path, media, _ = legacy_data
    report_path = tmp_path / "cli-report.json"
    args = ["-m", "bianliang.content.legacy_import", "--sqlite", str(path), "--frontend-data", str(media), "--report", str(report_path)]
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        # An unreachable target also proves that dry-run does not open PostgreSQL.
        result = run_command(args, "postgresql+psycopg://bianliang@127.0.0.1:1/unavailable")
        assert "mode: dry_run" in result.stdout
        first = run_command([*args, "--apply"], url)
        report = json.loads(report_path.read_text())
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                before = {table.name: conn.execute(select(table)).all() for table in Base.metadata.sorted_tables}
            second = run_command([*args, "--apply"], url)
            assert "mode: apply" in first.stdout and first.stdout == second.stdout
            assert json.loads(report_path.read_text()) == report
            with engine.connect() as conn:
                after = {table.name: conn.execute(select(table)).all() for table in Base.metadata.sorted_tables}
                assert conn.scalar(select(func.count()).select_from(m.Place)) == 8
            assert before == after
        finally:
            engine.dispose()


def test_cli_uses_moved_media_indexes_by_default(legacy_data, tmp_path):
    path, _, _ = legacy_data
    report_path = tmp_path / "default-media-report.json"
    run_command(
        ["-m", "bianliang.content.legacy_import", "--sqlite", str(path), "--report", str(report_path)],
        "postgresql+psycopg://bianliang@127.0.0.1:1/unavailable",
    )
    media = json.loads(report_path.read_text())["media"]
    assert media["missing_indexes"] == []
    assert media["read"] > 0


@pytest.mark.realdata
def test_real_legacy_snapshot_import(db_session, tmp_path):
    path = Path(__file__).resolve().parents[1] / "../data/tourism.sqlite3"
    if not path.is_file():
        pytest.skip("local legacy SQLite snapshot is absent")
    media = path.parent / "legacy-import"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    report_path = tmp_path / "realdata-report.json"
    report = importer.import_legacy(path, media, apply=True, session=db_session, report_path=report_path)
    attached = sum(len(row.media) for model in (m.CatalogItem, m.PlaceHighlight)
                   for row in db_session.scalars(select(model)))
    assert attached == report["media"]["attached"] >= 70
    assert report["media"]["read"] == attached + report["media"]["unattached"]
    assert report["media"]["unattached"] == len(report["media"]["issues"])
    assert all(issue["reason"] in ("unmatched_target", "missing_path") for issue in report["media"]["issues"])
    # S11 also reports titles that match after removing parenthetical qualifiers.
    assert Counter(group["item_type"] for group in report["possible_duplicates"]) == {"program": 22, "food": 10, "place": 2, "vendor": 2}
    for kind, expected in {"source": 683, "place": 467, "program": 787, "open_rule": 1195,
                           "food": 40, "vendor": 32, "entrance": 25, "highlight": 48, "facility": 26}.items():
        assert db_session.scalar(select(func.count()).select_from(importer.MODELS[kind])) == expected
        assert report["counts"][kind]["imported"] == expected
    for kind, expected in (("show_session", 1536), ("supply", 48)):
        imported = db_session.scalar(select(func.count()).select_from(importer.MODELS[kind]))
        assert imported + report["counts"][kind]["skipped"] == expected
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        original_lunch_vendors = {identity for identity, record in connection.execute(
            "SELECT id, record_json FROM city_facts WHERE kind = 'vendor'")
            if "午餐" in json.loads(record).get("meal_periods", [])}
    lunch_vendors = set(db_session.scalars(select(m.Vendor.vendor_id).where(m.Vendor.meal_periods.contains(["lunch"]))))
    assert len(lunch_vendors) > 0
    assert len(lunch_vendors) == len(original_lunch_vendors)
    assert lunch_vendors == original_lunch_vendors
    graphs = list(db_session.scalars(select(m.RouteGraph)))
    assert len(graphs) == 2 and all(graph.is_simulated for graph in graphs)
    assert json.loads(report_path.read_text()) == report
    assert sum(report["counts"][kind]["read"] for kind in importer.MODELS) == 4887
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
