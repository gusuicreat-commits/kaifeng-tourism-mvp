import logging

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bianliang.config import Settings
from bianliang.maps import api

JS_KEY, SECURITY_CODE, WEB_KEY = (digit * 32 for digit in "abc")


@pytest.fixture
def maps_client(monkeypatch):
    monkeypatch.setattr(api, "rates", api.OrderedDict())
    for name, value in (("AMAP_JS_KEY", JS_KEY), ("AMAP_JS_SECURITY_CODE", SECURITY_CODE),
                        ("AMAP_WEB_SERVICE_KEY", WEB_KEY)):
        monkeypatch.setenv(name, value)

    def reject_upstream():
        raise AssertionError("Map tests require a mocked upstream")

    monkeypatch.setattr(api, "upstream_client", reject_upstream)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(("name", "value"), [
    ("AMAP_JS_KEY", ""), ("AMAP_JS_SECURITY_CODE", ""), ("AMAP_JS_KEY", "invalid"),
    ("AMAP_JS_SECURITY_CODE", "invalid"), ("AMAP_WEB_SERVICE_KEY", JS_KEY),
])
def test_invalid_map_configuration_disables_sdk(maps_client, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    response = maps_client.get(f"{api.PREFIX}/config")
    data = response.json()
    assert response.status_code == 200 and not data["configured"] and data["key"] is None
    assert data["reason"] and data["version"] == "2.0" and data["service_host"] == api.SERVICE_HOST
    assert response.headers["cache-control"] == "no-store, private"
    assert maps_client.get(f"{api.SERVICE_HOST}/v3/ip").status_code == 503


@pytest.mark.parametrize("headers", [
    {"origin": "https://other.test"}, {"referer": "https://other.test/maps"},
    {"sec-fetch-site": "cross-site"}, {"origin": "null"}, {"origin": "http://["},
])
def test_proxy_rejects_cross_site(maps_client, headers):
    assert maps_client.get(f"{api.SERVICE_HOST}/v3/ip", headers=headers).status_code == 403


def test_proxy_rejects_unlisted_path_and_invalid_parameters(maps_client):
    assert maps_client.get(f"{api.SERVICE_HOST}/v3/geocode/geo").status_code == 404
    for query in ("jscode=caller", "url=https://other.test", "callback=invalid()", "key=one&Key=two", "s=1&s=2"):
        assert maps_client.get(f"{api.SERVICE_HOST}/v3/ip?{query}").status_code == 400
    assert maps_client.get(f"{api.SERVICE_HOST}/v3/ip?key=wrong").status_code == 403


def test_proxy_adds_credentials_and_removes_sensitive_response_data(maps_client, monkeypatch, caplog):
    def upstream(request):
        assert request.url.host == "webapi.amap.com" and request.url.path == "/v4/map/styles"
        assert request.url.params["jscode"] == SECURITY_CODE and request.url.params["key"] == JS_KEY
        assert request.url.params.get_list("s") == ["1"]
        return httpx.Response(200, content=f'callback("{SECURITY_CODE}:{WEB_KEY}:{JS_KEY}")',
                              headers={"content-type": "application/json", "set-cookie": SECURITY_CODE})

    monkeypatch.setattr(api, "upstream_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    config = maps_client.get(f"{api.PREFIX}/config").json()
    assert config["configured"] and config["key"] == JS_KEY and config["reason"] is None
    assert SECURITY_CODE not in str(config) and WEB_KEY not in str(config)
    assert all(secret not in repr(Settings()) for secret in (JS_KEY, SECURITY_CODE, WEB_KEY))
    with caplog.at_level(logging.INFO):
        response = maps_client.get(f"{api.SERVICE_HOST}/v4/map/styles?callback=callback&s=1&s=1",
                                   headers={"origin": "http://testserver", "referer": "http://testserver/trip"})
    assert response.status_code == 200 and response.text == 'callback("[redacted]:[redacted]:[redacted]")'
    assert response.headers["content-type"] == "application/javascript"
    assert response.headers["cache-control"] == "no-store, private" and "set-cookie" not in response.headers
    assert all(secret not in caplog.text for secret in (JS_KEY, SECURITY_CODE, WEB_KEY))
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s",
                               ("client", "GET", f"{api.SERVICE_HOST}/v3/ip?key={JS_KEY}", "1.1", 200), None)
    assert api.MapAccessLog().filter(record) and JS_KEY not in record.getMessage()


def test_map_window_resets_after_sixty_seconds(maps_client, monkeypatch):
    tick = [100.0]
    monkeypatch.setattr(api, "time", type("Clock", (), {"monotonic": staticmethod(lambda: tick[0])}))
    for _ in range(120):
        assert maps_client.get(f"{api.PREFIX}/config").status_code == 200
    assert maps_client.get(f"{api.PREFIX}/config").status_code == 429
    tick[0] += 60
    assert maps_client.get(f"{api.PREFIX}/config").status_code == 200
