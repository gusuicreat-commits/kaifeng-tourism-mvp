from contextlib import ExitStack
from datetime import time, timedelta
import json
import logging
import subprocess
import time as wall_time

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from bianliang.config import Settings
from bianliang.providers.coordinates import gcj02_point, wgs84_to_gcj02
from bianliang.providers.http import TokenBucket, amap_limiter
from bianliang.providers.live_check import run_checks
from bianliang.providers.models import ProviderSnapshot
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from tests.planning_helpers import DAY
from tests.provider_helpers import (DEPARTURE, DESTINATION, ORIGIN, PROVIDER_NOW, SECRET, fake_cli, hotels_payload,
                                    invoke, poi_payload, route_payload, settings, success_response, weather_payload)


@pytest.fixture
def providers(db_session, tmp_path):
    with ExitStack() as stack:
        calls = []

        def factory(handler=success_response, *, config=None, now=lambda: PROVIDER_NOW, trip_id=None):
            def handle(request):
                calls.append(request)
                return handler(request)
            client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(handle)))
            return ProviderService(SnapshotStore(session=db_session, now=now, trip_id=trip_id),
                                   settings=config or settings(fake_cli(tmp_path)), client=client)
        factory.calls = calls
        yield factory


def count(session):
    return session.scalar(select(func.count()).select_from(ProviderSnapshot))


@pytest.mark.parametrize("kind", ["walk", "drive", "taxi", "transit", "poi", "weather", "hotels"])
def test_success_has_source_timestamps_safe_parameters_and_snapshot(db_session, providers, kind):
    service = providers()
    result = invoke(service, kind)
    assert result.status == "ok" and result.data is not None and result.error is None
    assert not result.from_cache and result.valid_until > result.fetched_at
    assert result.source.endpoint_path.startswith("/") and "?" not in result.source.endpoint_path
    row = db_session.get(ProviderSnapshot, result.snapshot_id)
    assert row.params == result.params and row.data == result.data and row.status == "ok"
    assert SECRET not in result.model_dump_json() and SECRET not in str(row.params)
    ttl = timedelta(days=7 if kind == "walk" else 1) if kind in ("walk", "drive", "taxi", "transit", "poi") else timedelta(hours=3) if kind == "weather" else timedelta(minutes=3)
    assert result.valid_until - result.fetched_at == ttl
    if kind in ("walk", "drive", "taxi", "transit"):
        estimate = result.data["modes"][kind]
        assert estimate["source_ref"] == str(result.snapshot_id)
        assert estimate["minutes"] == {"walk": 13, "drive": 5, "taxi": 5, "transit": 11}[kind]
        assert "参考估计" in result.data["note"]
        assert providers.calls[-1].url.params["key"] == SECRET
        if kind == "transit":
            query = providers.calls[-1].url.params
            assert (query["city1"], query["city2"], query["date"], query["time"]) == ("410200", "410200", str(DAY), "09:00")
            assert estimate["cost"] == {"amount_minor": 250, "unit": "person", "known": True}
        elif kind == "taxi":
            assert estimate["cost"] == {"amount_minor": 1550, "unit": "vehicle", "known": True}
        else:
            assert estimate["cost"]["known"] is False
    elif kind == "weather":
        assert result.data == {"text_day": "多云", "text_night": "晴", "temp_min": "6", "temp_max": "16",
                               "precip": "0.0", "wind_scale_day": "1-3", "uv_index": "2"}
        assert providers.calls[-1].headers["X-QW-Api-Key"] == SECRET
    elif kind == "hotels":
        assert result.data["booked"] is False and result.data["occupancy_verified"] is False
        hotel = result.data["hotels"][0]
        assert hotel["hotel_id"] == "flyai:58391073" and hotel["price_minor"] == 5500
        assert hotel["rating"] is None and hotel["location"]["coordinate_system"] == "gcj02"
        assert hotel["price_basis"] == "display_reference"


def response_for(kind, case):
    if case == "timeout":
        raise httpx.ReadTimeout(SECRET)
    if case == "network":
        raise httpx.ConnectError(SECRET)
    if case == "5xx":
        return httpx.Response(503, text=SECRET)
    if case == "http_rate":
        return httpx.Response(429, text=SECRET)
    if case == "non_json":
        return httpx.Response(200, text="<html>" + SECRET)
    if case == "malformed":
        return httpx.Response(200, json={"status": "1", "code": "200", "daily": {}, "route": {}, "pois": {}})
    if kind == "weather":
        payload = {"code": "204" if case == "empty" else "429" if case == "rate" else "403", "message": SECRET}
    else:
        payload = {"status": "0", "infocode": "10004" if case == "rate" else "10001", "info": SECRET}
        if case == "empty":
            payload = {"status": "1", "pois": [], "route": {"transits": [], "paths": []}}
    return httpx.Response(200, json=payload)


@pytest.mark.parametrize("kind", ["walk", "drive", "taxi", "transit", "poi", "weather"])
@pytest.mark.parametrize("case,status", [("empty", "empty"), ("business", "upstream_error"), ("5xx", "unavailable"),
    ("timeout", "timeout"), ("network", "unavailable"), ("non_json", "invalid_response"), ("malformed", "invalid_response"),
    ("rate", "rate_limited"), ("http_rate", "rate_limited")])
def test_http_failures_never_supply_synthetic_data(db_session, providers, kind, case, status):
    result = invoke(providers(lambda request: response_for(kind, case)), kind)
    assert result.status == status and result.data is None
    if status in ("timeout", "unavailable", "rate_limited"):
        assert result.error.retryable is True
    assert result.valid_until is not None if status == "empty" else result.valid_until is None
    assert db_session.get(ProviderSnapshot, result.snapshot_id).data is None
    assert SECRET not in result.model_dump_json()


@pytest.mark.parametrize("case,status", [("empty", "empty"), ("business", "upstream_error"), ("5xx", "unavailable"),
    ("timeout", "timeout"), ("non_json", "invalid_response"), ("rate", "rate_limited"),
    ("oversize", "invalid_response"), ("malformed", "invalid_response"), ("exit", "upstream_error")])
def test_hotel_cli_failures_never_supply_synthetic_data(db_session, providers, tmp_path, case, status):
    payload = {"empty": {"data": {"hotels": []}}, "business": {"success": False, "message": SECRET},
               "5xx": {"statusCode": 503}, "rate": {"code": 429}, "malformed": {"data": {}},
               "exit": hotels_payload()}.get(case)
    body = {"non_json": "process.stdout.write('<html>" + SECRET + "');",
            "oversize": "process.stdout.write('x'.repeat(2*1024*1024+1));",
            "exit": "process.stdout.write(" + json.dumps(json.dumps(hotels_payload())) + "); process.exitCode=1;"}.get(case)
    service = providers(config=settings(fake_cli(tmp_path, payload, body=body)))
    if case == "timeout":
        def timeout(args, **kwargs):
            assert kwargs["timeout"] == 12
            raise subprocess.TimeoutExpired(args, 12, output=SECRET, stderr=SECRET)
        service.flyai.runner = timeout
    result = invoke(service, "hotels")
    assert result.status == status and result.data is None
    assert db_session.get(ProviderSnapshot, result.snapshot_id).data is None
    assert SECRET not in result.model_dump_json()


@pytest.mark.parametrize("kind", ["walk", "poi", "weather", "hotels"])
def test_missing_credentials_or_disabled_provider_is_not_configured(db_session, providers, kind):
    config = settings(amap_web_service_key="", qweather_api_key="", flyai_api_key="")
    result = invoke(providers(config=config), kind)
    assert result.status == "not_configured" and result.data is None and result.error.retryable is False
    assert providers.calls == [] and count(db_session) == 1


@pytest.mark.parametrize("kind,overrides", [("weather", {"qweather_enabled": False}),
    ("weather", {"qweather_api_host": "https://invalid.test/secret"}), ("hotels", {"flyai_enabled": False}),
    ("hotels", {"flyai_cli_path": "/not/a/cli"})])
def test_switches_host_and_missing_cli_stop_requests(providers, kind, overrides):
    result = invoke(providers(config=settings(**overrides)), kind)
    assert result.status == "not_configured" and not providers.calls


@pytest.mark.parametrize("days", [-3, 1, 8])
def test_weather_date_absent_from_returned_forecast_is_out_of_range(providers, days):
    result = invoke(providers(), "weather", day=DAY + timedelta(days=days))
    assert result.status == "out_of_range" and result.data is None and not result.error.retryable


@pytest.mark.parametrize("kind", ["walk", "drive", "transit", "poi", "weather", "hotels"])
def test_cache_hit_reuses_snapshot_and_expiry_appends(db_session, providers, kind):
    now = [PROVIDER_NOW]
    service = providers(now=lambda: now[0])
    first = invoke(service, kind)
    second = invoke(service, kind)
    assert second.from_cache and second.snapshot_id == first.snapshot_id
    assert second.fetched_at == first.fetched_at and count(db_session) == 1
    now[0] = first.valid_until
    third = invoke(service, kind)
    assert not third.from_cache and third.snapshot_id != first.snapshot_id
    assert count(db_session) == 2


@pytest.mark.parametrize("changes", [{"mode": "taxi"}, {"origin": (114.348, 34.809)}, {"destination": (114.355, 34.788)}])
def test_route_cache_includes_each_required_dimension(db_session, providers, changes):
    service = providers()
    first = invoke(service, "drive")
    changed = invoke(service, "drive", **changes)
    assert first.status == changed.status == "ok" and not changed.from_cache
    assert count(db_session) == len(providers.calls) == 2


@pytest.mark.parametrize("mode,reused", [("walk", True), ("taxi", True), ("drive", True), ("transit", False)])
def test_route_cache_across_business_dates_keeps_snapshot_params(db_session, providers, mode, reused):
    service = providers()
    first_day = DAY.replace(day=23)
    second_day = first_day + timedelta(days=1)
    first = invoke(service, mode, day=first_day)
    second = invoke(service, mode, day=second_day)
    assert first.status == second.status == "ok"
    assert second.from_cache is reused
    assert (second.snapshot_id == first.snapshot_id) is reused
    assert count(db_session) == len(providers.calls) == (1 if reused else 2)
    assert first.params["date"] == str(first_day)
    assert second.params["date"] == str(first_day if reused else second_day)
    assert first.params["time"] == second.params["time"] == (None if mode == "walk" else "09:00")


@pytest.mark.parametrize("mode", ["drive", "taxi", "transit"])
def test_route_rounds_coordinates_and_only_transit_cache_uses_time_bucket(db_session, providers, mode):
    service = providers()
    first = invoke(service, mode)
    same = invoke(service, mode, origin=(114.3470001, 34.8090001), departure=time(9, 29, 59))
    assert same.from_cache and same.snapshot_id == first.snapshot_id
    later = invoke(service, mode, departure=time(9, 30))
    assert later.from_cache is (mode != "transit")
    assert count(db_session) == len(providers.calls) == (2 if mode == "transit" else 1)
    assert later.params["time"] == ("09:30" if mode == "transit" else "09:00")


@pytest.mark.parametrize("changes", [{"check_in": DAY - timedelta(days=1)}, {"check_out": DAY + timedelta(days=2)},
    {"adults": 3}, {"max_price": 200}])
def test_hotel_cache_includes_stay_adults_and_price(db_session, providers, changes):
    service = providers()
    invoke(service, "hotels")
    assert not invoke(service, "hotels", **changes).from_cache
    assert count(db_session) == 2


def test_weather_cache_rounding_and_location_dimensions(db_session, providers):
    service = providers()
    first = invoke(service, "weather", lon=114.3401, lat=34.8001)
    same = invoke(service, "weather", lon=114.3402, lat=34.8002)
    assert same.from_cache and same.snapshot_id == first.snapshot_id
    assert not invoke(service, "weather", lon=114.36, lat=34.80).from_cache
    assert not invoke(service, "weather", lon=114.34, lat=34.82).from_cache
    assert count(db_session) == 3


def test_failed_queries_are_never_cached_and_empty_queries_are_cached(db_session, providers):
    replies = iter([httpx.Response(503), httpx.Response(200, json={"status": "1", "pois": []})])
    service = providers(lambda request: next(replies))
    first, second, third = (invoke(service, "poi") for _ in range(3))
    assert first.status == "unavailable" and second.status == third.status == "empty"
    assert third.from_cache and third.snapshot_id == second.snapshot_id and count(db_session) == 2


def test_poi_limit_and_search_dimensions_do_not_write_catalog(db_session, providers):
    payload = poi_payload()
    payload["pois"] *= 15
    service = providers(lambda request: httpx.Response(200, json=payload))
    result = invoke(service, "poi")
    assert len(result.data) == 10 and result.data[0]["location"]["coordinate_system"] == "gcj02"
    assert not service.amap.amap_poi_search("开封府").from_cache
    assert not service.amap.amap_poi_search("开封北站", city="郑州").from_cache
    assert db_session.scalar(text("SELECT count(*) FROM catalog_items")) == 0


def test_wgs84_conversion_matches_known_point_and_unknown_stays_unknown():
    assert wgs84_to_gcj02(116.404, 39.915) == pytest.approx((116.41024449916938, 39.91640428150164), abs=1e-8)
    assert wgs84_to_gcj02(-74, 40) == (-74, 40)
    assert gcj02_point(114, 34, "unknown") is None
    assert gcj02_point(None, 34, "gcj02") is None
    assert gcj02_point(114, 34, "gcj02") == (114, 34)


def test_token_bucket_ten_calls_respect_qps_and_shared_instances():
    limiter = TokenBucket(10)
    started = wall_time.monotonic()
    for _ in range(10):
        limiter.acquire()
    elapsed = wall_time.monotonic() - started
    assert 0.89 <= elapsed < 3
    assert amap_limiter(3) is amap_limiter(3)


def test_amap_ten_distinct_queries_share_configured_qps_limit(providers):
    service = providers(config=settings(amap_qps=3))
    started = wall_time.monotonic()
    for index in range(10):
        assert service.amap.amap_poi_search(f"test-{index}").status == "ok"
    assert wall_time.monotonic() - started >= 2.99
    assert len(providers.calls) == 10


def test_hotel_timeout_terminates_actual_fake_cli(providers, tmp_path):
    service = providers(config=settings(fake_cli(tmp_path, body="setTimeout(() => {}, 30000);")))
    started = wall_time.monotonic()
    result = invoke(service, "hotels")
    assert result.status == "timeout" and result.data is None and result.error.retryable
    assert 11.9 <= wall_time.monotonic() - started < 20


def test_cli_environment_and_arguments_are_isolated(providers, tmp_path, monkeypatch):
    monkeypatch.setenv("FLYAI_BASE_URL", "https://must-not-be-used.test")
    monkeypatch.setenv("DEBUG_FLYAI", "true")
    monkeypatch.setenv("NODE_OPTIONS", "--must-not-be-used")
    body = """
const assert = require('node:assert/strict');
assert.deepEqual(Object.keys(process.env).filter(key => key !== '__CF_USER_TEXT_ENCODING').sort(), ['FLYAI_API_KEY', 'PATH']);
assert.deepEqual(process.argv.slice(2), ['search-hotel', '--dest-name', '开封', '--check-in-date', '2026-11-17', '--check-out-date', '2026-11-18', '--max-price', '200.00']);
assert.equal(process.env.FLYAI_API_KEY, 'TEST-SECRET-123');
process.stdout.write(JSON.stringify({data: {hotels: []}}));
"""
    service = providers(config=settings(fake_cli(tmp_path, body=body)))
    def inspect_run(args, **kwargs):
        assert set(kwargs["env"]) == {"PATH", "FLYAI_API_KEY"}
        return subprocess.run(args, **kwargs)
    service.flyai.runner = inspect_run
    assert invoke(service, "hotels", max_price=200).status == "empty"


@pytest.mark.parametrize("display,expected", [(None, None), ("¥55", 5500), ("￥55.50", 5550), ("55起", 5500), ("unknown", None)])
def test_hotel_price_and_location_missing_values_are_not_invented(providers, tmp_path, display, expected):
    payload = hotels_payload()
    payload["data"]["hotels"][0].update(price=display, latitude=None, longitude=None)
    service = providers(config=settings(fake_cli(tmp_path, payload)))
    result = invoke(service, "hotels")
    hotel = result.data["hotels"][0]
    assert hotel["price_minor"] == expected and hotel["location"] is None and hotel["rating"] is None


def test_snapshots_cannot_be_updated_or_deleted(db_session, providers):
    invoke(providers(), "poi")
    for command in ("UPDATE provider_snapshots SET status='unavailable'", "DELETE FROM provider_snapshots"):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.execute(text(command))


def test_secrets_never_appear_in_success_failure_snapshots_logs_or_settings(db_session, providers, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    results = []
    for kind in ("walk", "drive", "taxi", "transit", "poi", "weather"):
        def secret_success(request, kind=kind):
            if kind == "poi":
                payload = poi_payload()
                payload["pois"][0]["address"] = SECRET
            elif kind == "weather":
                payload = weather_payload()
                payload["daily"][0]["textDay"] = SECRET
            else:
                payload = route_payload(kind)
                payload["info"] = SECRET
            return httpx.Response(200, json=payload)
        results.append(invoke(providers(secret_success), kind))
        for case in ("business", "5xx", "timeout", "non_json", "rate", "network"):
            # Distinct parameters keep success-cache hits from bypassing failure paths.
            config = settings(amap_web_service_key=SECRET, qweather_api_host=f"{case}.example.test")
            service = providers(lambda request, case=case: response_for(kind, case), config=config)
            if kind == "poi":
                kwargs = {"keywords": case}
            elif kind == "weather":
                kwargs = {"day": DAY + timedelta(days=len(results))}
            else:
                kwargs = {"origin": (ORIGIN[0] + 0.0001 * len(results), ORIGIN[1])}
            results.append(invoke(service, kind, **kwargs))
            assert results[-1].status != "ok"
    payload = hotels_payload()
    payload["data"]["hotels"][0]["address"] = SECRET
    service = providers(config=settings(fake_cli(tmp_path, payload)))
    results.append(invoke(service, "hotels"))
    for index, payload in enumerate(({"success": False, "message": SECRET}, {"statusCode": 503, "message": SECRET}, {"code": 429, "message": SECRET})):
        service = providers(config=settings(fake_cli(tmp_path, payload)))
        results.append(invoke(service, "hotels", adults=index+3))
    rows = [dict(row) for row in db_session.execute(select(ProviderSnapshot.__table__)).mappings()]
    assert SECRET not in str(rows)
    assert SECRET not in " ".join(result.model_dump_json() for result in results)
    assert SECRET not in caplog.text and SECRET not in repr(settings())
    assert any("[REDACTED]" in record.getMessage() for record in caplog.records)


def test_settings_reads_provider_environment_without_loading_files(monkeypatch):
    for name, val in {"AMAP_WEB_SERVICE_KEY": SECRET, "QWEATHER_API_KEY": SECRET, "QWEATHER_API_HOST": "host.example.test",
        "QWEATHER_ENABLED": "true", "FLYAI_API_KEY": SECRET, "FLYAI_ENABLED": "1", "FLYAI_CLI_PATH": "/tmp/fake.cjs",
        "BL_AMAP_QPS": "4", "BL_PROVIDER_TIMEOUT_SECONDS": "6"}.items():
        monkeypatch.setenv(name, val)
    config = Settings()
    assert config.amap_web_service_key.get_secret_value() == SECRET
    assert config.qweather_api_key.get_secret_value() == config.flyai_api_key.get_secret_value() == SECRET
    assert config.qweather_api_host == "host.example.test" and config.qweather_enabled and config.flyai_enabled
    assert config.flyai_cli_path == "/tmp/fake.cjs" and config.amap_qps == 4 and config.provider_timeout_seconds == 6
    monkeypatch.delenv("BL_AMAP_QPS")
    monkeypatch.delenv("BL_PROVIDER_TIMEOUT_SECONDS")
    assert Settings().amap_qps == 3 and Settings().provider_timeout_seconds == 8


def test_live_check_uses_bounded_queries_and_only_safe_summaries(providers, capsys):
    service = providers()
    run_checks(service, ORIGIN, DESTINATION, today=DAY)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5 and all(" ok false " in line for line in lines)
    assert lines[0].startswith("amap route") and lines[1].startswith("amap route")
    assert "count=1" in lines[2] and "temp_min=6" in lines[3] and "count=1" in lines[4]
    assert SECRET not in str(lines) and len(providers.calls) == 4
    service = providers(config=settings(amap_web_service_key="", qweather_api_key="", flyai_api_key=""))
    run_checks(service, None, None, today=DAY, skip_hotels=True)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4 and all("not_configured" in line for line in lines)


@pytest.mark.parametrize("departure,period,representative", [
    (time(5, 59, 59), "evening", "20:00"), (time(6), "daytime", "10:00"),
    (time(18, 59, 59), "daytime", "10:00"), (time(19), "evening", "20:00"),
])
def test_public_transit_uses_local_today_only_on_wire(db_session, providers, departure, period, representative):
    service = providers(now=lambda: PROVIDER_NOW.replace(hour=16))
    result = invoke(service, "transit", public=True, day=DAY + timedelta(days=5), departure=departure)
    query = providers.calls[0].url.params
    assert (query["city1"], query["city2"], query["date"], query["time"]) == ("410200", "410200", str(DAY), representative)
    row = db_session.get(ProviderSnapshot, result.snapshot_id)
    assert row.params == result.params == {"origin": "114.347000,34.809000", "destination": "114.354000,34.788000",
                                          "mode": "transit", "period": period}
    assert row.cache_key == SnapshotStore.cache_key(row.params)
    assert row.trip_id is None and row.valid_until - row.fetched_at == timedelta(days=7)
    assert result.data["note"].endswith("公交耗时按常规时段估算，发车以现场为准。")


@pytest.mark.parametrize("mode", ["walk", "drive", "taxi", "transit"])
def test_unowned_public_route_failures_and_missing_coordinates_are_not_saved(db_session, providers, mode):
    service = providers(lambda request: httpx.Response(503))
    failed = invoke(service, mode, public=True)
    missing = invoke(service, mode, public=True, origin=None)
    assert failed.status == "unavailable" and missing.reason == "coordinate_unavailable"
    assert failed.valid_until is missing.valid_until is None
    assert len(providers.calls) == 1 and count(db_session) == 0
