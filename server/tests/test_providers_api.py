import pytest
from sqlalchemy import func, select

from bianliang.content.models import Place
from bianliang.providers.api import get_providers
from bianliang.providers.models import ProviderSnapshot
from tests.planning_helpers import DAY
from tests.test_providers import providers  # noqa: F401


@pytest.fixture
def provider_client(client, providers):
    from bianliang.main import app

    app.dependency_overrides[get_providers] = lambda: providers()
    yield client


@pytest.mark.parametrize("path", ["route", "poi", "weather", "hotels"])
def test_provider_api_requires_parameters(provider_client, path):
    assert provider_client.get(f"/api/v2/providers/{path}").status_code == 422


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
])
def test_provider_api_rejects_invalid_parameters_without_upstream(provider_client, providers, path):
    assert provider_client.get("/api/v2/providers/" + path).status_code == 422
    assert not providers.calls
