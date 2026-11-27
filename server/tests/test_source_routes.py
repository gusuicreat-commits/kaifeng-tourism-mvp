from scripts.catalog_files import ROUTE_DIR, read_json, write_json
from scripts.source_routes import Registry, build_registry, statistics


def test_registry_binds_evidence_and_keeps_unbound_failures(tmp_path):
    package = tmp_path / "20261127-test"
    shared = "https://example.test/schedule"
    backup = "https://www.example.gov.cn/guides"
    write_json(package / "source.json", [
        {"source_id": "official", "url": shared, "source_type": "official", "observed_at": "2026-11-25"},
        {"source_id": "official_other", "url": shared, "source_type": "official", "observed_at": "2026-11-25"},
        {"source_id": "government", "url": backup, "observed_at": "2026-11-25"},
    ])
    write_json(package / "regular_opening_rule.json", [
        {"regular_rule_id": "rule_one", "place_id": "one", "source_ids": ["official", "official_other", "government"],
         "opens_time": "09:00"},
        {"regular_rule_id": "rule_two", "place_id": "two", "source_ids": ["official"], "opens_time": "10:00"},
    ])
    write_json(package / "raw/manifest.json", {"entries": [
        {"url": shared, "place_id": "one", "path": "raw/one.txt", "http_status": 403, "date": "2026-11-26"},
        {"url": "https://example.test/unrelated", "path": "raw/other.txt", "date": "2026-11-26", "outcome": "empty_body"},
    ]})
    (package / "raw/one.txt").write_text("Forbidden")
    report = tmp_path / "D19.report.md"
    report.write_text("## 失败记录\n| `raw/report-only.txt` | HTTP 429 | <https://search.example.test/> |\n")
    rows = {"place": {"one": {"name": "景点甲"}, "two": {"name": "景点乙"}}}
    result = build_registry(rows, Registry(), [package], {package.name: report})
    assert statistics(result)["by_fact"] == {"opening": 3}
    official, fallback, another = result.routes
    assert official.object.name == "景点甲" and official.first_bundle == package.name
    assert official.backup_route_ids == [fallback.route_id]
    assert official.related_route_ids == [another.route_id] and another.last_failure is None
    assert official.last_failure.reason == "http_403" and official.last_success.result == "opens_time=09:00"
    assert official.last_failure.evidence == f"{package.name}/raw/one.txt"
    assert {row.observation.reason for row in result.unbound_failures} == {"empty_body", "http_429"}

    official.extraction.selector = "#open-time"
    official.needs_review = False
    update = tmp_path / "20261129-merge"
    attempts = [{"route_id": official.route_id, "observed_at": f"2026-11-{day}", "outcome": "failure",
                 "reason": "http_401", "result": "登录墙"} for day in (27, 28)]
    write_json(update / "route_attempts.json", attempts)
    build_registry(rows, result, [update], {}, include_database=False)
    assert official.status == "inactive" and official.consecutive_failures == 3
    first = result.model_dump()
    build_registry(rows, result, [update], {}, include_database=False)
    assert result.model_dump() == first
    attempts.append({"route_id": official.route_id, "observed_at": "2026-11-29", "outcome": "success", "result": "开放文字恢复"})
    write_json(update / "route_attempts.json", attempts)
    build_registry(rows, result, [update], {}, include_database=False)
    assert official.status == "effective" and official.consecutive_failures == 0
    assert official.extraction.selector == "#open-time" and not official.needs_review


def test_registry_uses_only_field_scoped_database_evidence_for_place():
    rows = {
        "source": {"source": {"source_id": "source", "url": "https://example.test/point", "source_type": "map"}},
        "place": {"place": {"place_id": "place", "name": "景点", "longitude": 114.3, "price_band_text": "50 元"}},
        "fact_evidence": {"entry": {"evidence_id": "entry", "object_type": "place", "object_id": "place",
                                    "source_id": "source", "field": "longitude", "publish_status": "published"}},
    }
    result = build_registry(rows, Registry(), [], {})
    assert len(result.routes) == 1
    route = result.routes[0]
    assert route.fact_type == "coordinates" and route.coordinate_scopes == ["point"]
    assert route.first_bundle is None and route.last_success.date is None


def test_schema_matches_registry_contract():
    assert read_json(ROUTE_DIR / "schema.json") == {"$schema": "https://json-schema.org/draft/2020-12/schema",
                                                   **Registry.model_json_schema()}
