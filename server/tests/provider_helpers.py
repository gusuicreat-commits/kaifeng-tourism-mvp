from datetime import UTC, datetime, time, timedelta
import json

import httpx

from bianliang.config import Settings
from tests.planning_helpers import DAY

SECRET = "TEST-SECRET-123"
ORIGIN = (114.347, 34.809)
DESTINATION = (114.354, 34.788)
DEPARTURE = time(9, 12)
PROVIDER_NOW = datetime.combine(DAY - timedelta(days=1), time(8), UTC)


def settings(cli_path="", **overrides):
    values = dict(amap_web_service_key=SECRET, qweather_api_key=SECRET, qweather_enabled=True,
                  qweather_api_host="weather.example.test", flyai_api_key=SECRET, flyai_enabled=True,
                  flyai_cli_path=str(cli_path), amap_qps=10000)
    values.update(overrides)
    return Settings(**values)


def route_payload(mode="walk"):
    path = {"distance": "2400", "cost": {"duration": "721"}}
    route = {"paths": [path]}
    if mode in ("drive", "taxi"):
        path["cost"]["duration"] = "300"
        route["taxi_cost"] = "15.50"
    elif mode == "transit":
        route = {"transits": [{"distance": "3100", "cost": {"duration": "601", "transit_fee": "2.50"}}]}
    return {"status": "1", "infocode": "10000", "route": route}


def poi_payload():
    return {"status": "1", "infocode": "10000", "pois": [
        {"id": "B0001", "name": "测试车站", "address": "测试路", "location": "114.347,34.809", "type": "交通设施服务"}]}


def weather_payload():
    return {"code": "200", "daily": [{"fxDate": str(DAY), "textDay": "多云", "textNight": "晴",
             "tempMin": "6", "tempMax": "16", "precip": "0.0", "windScaleDay": "1-3", "uvIndex": "2"}]}


def hotels_payload():
    return {"success": True, "data": {"hotels": [{"shId": "58391073", "name": "测试酒店", "address": "测试路50号",
            "price": "¥55", "rate": None, "latitude": "34.801728", "longitude": "114.330416"}]}}


def fake_cli(tmp_path, payload=None, *, body=None):
    path = tmp_path / "fake-flyai.cjs"
    path.write_text(body if body is not None else "process.stdout.write(" + json.dumps(json.dumps(
        payload if payload is not None else hotels_payload(), ensure_ascii=False)) + ");", encoding="utf-8")
    return path


def success_response(request):
    if request.url.host == "weather.example.test":
        return httpx.Response(200, json=weather_payload())
    if request.url.path.endswith("/text"):
        return httpx.Response(200, json=poi_payload())
    mode = "transit" if "/transit/" in request.url.path else "drive" if request.url.path.endswith("driving") else "walk"
    return httpx.Response(200, json=route_payload(mode))


def invoke(service, kind, **overrides):
    if kind in ("walk", "drive", "taxi", "transit"):
        args = dict(origin=ORIGIN, destination=DESTINATION, mode=kind, day=DAY, departure=DEPARTURE)
        args.update(overrides)
        return service.amap.route(**args)
    if kind == "poi":
        return service.amap.amap_poi_search(**(dict(keywords="开封北站") | overrides))
    if kind == "weather":
        return service.qweather.qweather_daily(**(dict(lon=ORIGIN[0], lat=ORIGIN[1], day=DAY) | overrides))
    return service.flyai.flyai_hotel_search(**(dict(check_in=DAY, check_out=DAY.replace(day=18), adults=2) | overrides))
