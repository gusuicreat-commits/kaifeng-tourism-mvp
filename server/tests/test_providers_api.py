from datetime import UTC, datetime, time, timedelta
import json
from subprocess import CompletedProcess
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

from bianliang.content.models import Place
from bianliang.planner.contract import Location
from bianliang.providers.amap import AmapTransferProvider
from bianliang.workspace.models import Trip
from bianliang.providers.api import get_providers
from bianliang.providers.models import ProviderSnapshot
from tests.planning_helpers import DAY
from tests.provider_helpers import hotels_payload
from tests.test_providers import providers  # noqa: F401
from tests.test_workspace import BASE, OWNER, create_trip


@pytest.fixture
def provider_client(client, providers):
    from bianliang.main import app

    app.dependency_overrides[get_providers] = lambda: providers()
    yield client


@pytest.mark.parametrize("path", ["route", "poi", "regeo", "weather", "hotels"])
def test_provider_api_requires_parameters(provider_client, path):
    assert provider_client.get(f"/api/v2/providers/{path}").status_code == 422


def test_hotel_api_rejects_yesterday_even_when_todays_quote_is_still_cached(client, providers, db_session):
    from bianliang.main import app

    before_midnight = datetime.combine(DAY, time(15, 59), UTC)
    now = [before_midnight]
    service = providers(now=lambda: now[0])
    service.flyai.runner = Mock(return_value=CompletedProcess([], 0, stdout=json.dumps(hotels_payload()).encode()))
    app.dependency_overrides[get_providers] = lambda: service
    url = f"/api/v2/providers/hotels?check_in={DAY}&check_out={DAY + timedelta(days=1)}&adults=2"
    today = client.get(url).json()
    assert today["status"] == "ok"
    service.flyai.runner.assert_called_once()

    now[0] += timedelta(minutes=1)
    assert now[0] < datetime.fromisoformat(today["valid_until"])
    yesterday = client.get(url).json()
    assert yesterday["status"] == "out_of_range" and yesterday["data"] is None
    assert yesterday["error"] == {"code": "check_in_in_past", "retryable": False}
    assert not yesterday["from_cache"] and yesterday["snapshot_id"] != today["snapshot_id"]
    assert db_session.get(ProviderSnapshot, UUID(yesterday["snapshot_id"])).status == "out_of_range"
    service.flyai.runner.assert_called_once()

    service.flyai.settings.flyai_enabled = False
    assert client.get(url).json()["status"] == "not_configured"
    service.flyai.runner.assert_called_once()


@pytest.mark.parametrize(("payload", "status", "cached"), [
    ({"status": "1", "regeocode": {"formatted_address": "测试地址", "pois": [
        {"id": "far", "name": "远处", "distance": "50"}, {"id": "missing", "name": "距离未知"},
        {"id": "near", "name": "近处", "distance": "10"}]}}, "ok", True),
    ({"status": "1", "regeocode": {"formatted_address": []}}, "empty", True),
    ({"status": "0", "infocode": "10001", "info": "upstream internal detail"}, "upstream_error", False),
    ({"status": "1", "regeocode": {"formatted_address": 123}}, "invalid_response", False),
])
def test_regeo_returns_provider_result_and_reuses_only_valid_snapshots(client, providers, payload, status, cached):
    from bianliang.main import app

    def upstream(request):
        assert request.url.path == "/v3/geocode/regeo"
        assert request.url.params["location"] == "114.350000,34.800000"
        assert request.url.params["extensions"] == "all"
        return httpx.Response(200, json=payload)

    def scoped_service(trip_id: UUID):
        return providers(upstream, trip_id=trip_id)
    app.dependency_overrides[get_providers] = scoped_service
    trip = create_trip(client)
    url = f"{BASE}/{trip['trip_id']}/providers/regeo?lon=114.35&lat=34.8"
    first = client.get(url, headers=OWNER).json()
    second = client.get(url, headers=OWNER).json()
    assert first["status"] == status and first["capability"] == "regeo"
    assert first["from_cache"] is False and second["from_cache"] == cached
    assert (first["snapshot_id"] == second["snapshot_id"]) == cached
    assert len(providers.calls) == (1 if cached else 2)
    if cached:
        assert datetime.fromisoformat(first["valid_until"]) - datetime.fromisoformat(first["fetched_at"]) == timedelta(days=1)
    assert first["data"] == ({"formatted_address": "测试地址", "nearest_poi": {"name": "近处", "poi_id": "near"}}
                             if status == "ok" else None)
    assert "upstream internal detail" not in str(first)


def test_regeo_without_credentials_does_not_call_upstream(client, providers):
    from bianliang.config import Settings
    from bianliang.main import app

    app.dependency_overrides[get_providers] = lambda: providers(config=Settings())
    response = client.get("/api/v2/providers/regeo?lon=114.35&lat=34.8").json()
    assert response["status"] == "not_configured" and response["data"] is None and providers.calls == []


def test_free_text_and_coordinates_have_no_unowned_history(client, db_session, providers):
    from bianliang.main import app

    app.dependency_overrides[get_providers] = lambda: providers()
    for path in ('poi?keywords=private', 'regeo?lon=114.35&lat=34.8'):
        response = client.get('/api/v2/providers/' + path)
        assert response.status_code == 200 and not response.json()['from_cache']
    assert db_session.scalar(select(func.count()).select_from(ProviderSnapshot)) == 0
    del app.dependency_overrides[get_providers]
    trips = [create_trip(client)['trip_id'] for _ in range(2)]
    for trip in trips:
        path = f'{BASE}/{trip}/providers/poi?keywords=private'
        assert client.get(path, headers={'X-BL-Owner': 'someone-else'}).status_code == 404
        response = client.get(path, headers=OWNER)
        assert response.status_code == 200 and response.json()['status'] == 'not_configured'
    assert set(db_session.scalars(select(ProviderSnapshot.trip_id))) == {UUID(trip) for trip in trips}


@pytest.mark.parametrize("path", [
    "route?from_place_id=start&to_place_id=end&mode=walk&date=2026-11-17&time=09:00",
    "weather?place_id=park&date=2026-11-17",
    "weather?place_id=nonexistent&date=2026-11-17",
])
def test_missing_and_unknown_coordinates_are_empty_without_upstream(provider_client, planning_catalog, providers, path):
    response = provider_client.get("/api/v2/providers/" + path)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "empty" and data["reason"] == "coordinate_unavailable" and data["data"] is None
    assert providers.calls == []


@pytest.mark.parametrize("system", ["gcj02", "GCJ02", " WGS84 "])
def test_route_and_weather_api_use_known_coordinates_and_reuse_snapshot(provider_client, db_session, planning_catalog, providers, system):
    for identity, lon, lat in (("start", 114.347, 34.809), ("end", 114.354, 34.788)):
        place = db_session.get(Place, identity)
        place.longitude, place.latitude, place.coordinate_system = lon, lat, system
    db_session.flush()
    url = f"/api/v2/providers/route?from_place_id=start&to_place_id=end&mode=transit&date={DAY}&time=09:12"
    first = provider_client.get(url).json()
    cached = provider_client.get(url).json()
    assert first["status"] == "ok" and cached["from_cache"] and first["snapshot_id"] == cached["snapshot_id"]
    weather = provider_client.get(f"/api/v2/providers/weather?place_id=start&date={DAY}").json()
    assert weather["status"] == "ok" and weather["data"]["temp_min"] == "6"
    assert len(providers.calls) == db_session.scalar(select(func.count()).select_from(ProviderSnapshot)) == 2


def test_a_shared_route_keeps_no_travellers_date_or_time(client, db_session, planning_catalog, providers):
    # 12-08 review: a planned trip's catalog leg is shared across trips, so its record must not carry that trip's
    # date and start time, which anyone asking for the same leg would otherwise read back.
    from bianliang.main import app

    ends = []
    for identity, lon, lat in (("start", 114.347, 34.809), ("end", 114.354, 34.788)):
        place = db_session.get(Place, identity)
        place.longitude, place.latitude, place.coordinate_system = lon, lat, "gcj02"
        ends.append(Location(loc_id=f"place:{identity}", place_id=identity, label=identity, lon=lon, lat=lat, coordinate_system="gcj02"))
    trip = Trip(owner_ref="traveller")
    db_session.add(trip)
    db_session.flush()
    planned = AmapTransferProvider(providers(trip_id=trip.trip_id).amap, departure_time=time(8, 40)).estimate(*ends, ["drive"], DAY)
    row = db_session.get(ProviderSnapshot, UUID(planned.source_ref["snapshot_id"]))
    assert row.trip_id is None and row.params == {"origin": "114.347000,34.809000", "destination": "114.354000,34.788000", "mode": "drive"}
    app.dependency_overrides[get_providers] = lambda: providers()
    later = client.get(f"/api/v2/providers/route?from_place_id=start&to_place_id=end&mode=drive&date={DAY + timedelta(days=1)}&time=14:00").json()
    assert later["from_cache"] and later["snapshot_id"] == str(row.snapshot_id) and later["params"] == row.params
    walk = client.get(f"/api/v2/providers/route?from_place_id=end&to_place_id=start&mode=walk&date={DAY}&time=09:00").json()
    assert walk["status"] == "ok" and "date" not in db_session.get(ProviderSnapshot, UUID(walk["snapshot_id"])).params
    assert len(providers.calls) == 2


def test_a_planned_transit_leg_stays_with_its_trip(client, db_session, planning_catalog, providers):
    # 12-09 review: a transit quote is keyed by date and start time. Shared, the public route lookup would show that
    # someone planned that catalog leg for that date and time, so the planned one stays with its trip.
    from bianliang.main import app

    ends = []
    for identity, lon, lat in (("start", 114.347, 34.809), ("end", 114.354, 34.788)):
        place = db_session.get(Place, identity)
        place.longitude, place.latitude, place.coordinate_system = lon, lat, "gcj02"
        ends.append(Location(loc_id=f"place:{identity}", place_id=identity, label=identity, lon=lon, lat=lat, coordinate_system="gcj02"))
    trip = Trip(owner_ref="traveller")
    db_session.add(trip)
    db_session.flush()
    routes = AmapTransferProvider(providers(trip_id=trip.trip_id).amap, departure_time=time(8, 40))
    routes.prefetch([(*ends, ["transit"])], DAY)
    planned = routes.estimate(*ends, ["transit"], DAY)
    row = db_session.get(ProviderSnapshot, UUID(planned.source_ref["snapshot_id"]))
    assert row.trip_id == trip.trip_id and row.params["date"] == str(DAY)
    app.dependency_overrides[get_providers] = lambda: providers()
    asked = client.get(f"/api/v2/providers/route?from_place_id=start&to_place_id=end&mode=transit&date={DAY}&time=08:40").json()
    assert asked["status"] == "ok" and not asked["from_cache"] and asked["snapshot_id"] != str(row.snapshot_id)
    assert len(providers.calls) == 2


def test_poi_and_hotels_api_return_candidates_without_mutating_public_data(provider_client, db_session, planning_catalog):
    count = db_session.scalar(select(func.count()).select_from(Place))
    poi = provider_client.get("/api/v2/providers/poi", params={"keywords": "开封北站"}).json()
    assert poi["status"] == "ok" and len(poi["data"]) == 1
    hotels = provider_client.get("/api/v2/providers/hotels", params={
        "check_in": str(DAY), "check_out": "2026-11-18", "adults": 2, "max_price": "200"}).json()
    assert hotels["status"] == "ok" and hotels["data"]["occupancy_verified"] is False
    assert db_session.scalar(select(func.count()).select_from(Place)) == count


@pytest.mark.parametrize("path", [
    "hotels?check_in=2026-11-18&check_out=2026-11-17&adults=2",
    "hotels?check_in=2026-11-17&check_out=2026-11-18&adults=0",
    "hotels?check_in=2026-11-17&check_out=2026-11-18&adults=2&max_price=-1",
    "route?from_place_id=start&to_place_id=end&mode=bad&date=2026-11-17&time=09:00",
    "route?from_place_id=start&to_place_id=end&mode=walk&date=2026-11-17&time=bad",
    "weather?place_id=park&date=invalid",
    "poi?keywords=%20%20",
    "regeo?lon=181&lat=34.8",
    "regeo?lon=114.35&lat=NaN",
])
def test_provider_api_rejects_invalid_parameters_without_upstream(provider_client, providers, path):
    assert provider_client.get("/api/v2/providers/" + path).status_code == 422
    assert not providers.calls
