from datetime import date, timedelta
import re

import httpx

from bianliang.config import Settings
from bianliang.providers.http import get_json, numeric_code
from bianliang.providers.schemas import Outcome, ProviderResult, Source, failure
from bianliang.providers.security import protect_http_logs
from bianliang.providers.snapshots import SnapshotStore

SOURCE = Source(name="和风天气", endpoint_path="/v7/weather/7d")
FIELDS = {"text_day": "textDay", "text_night": "textNight", "temp_min": "tempMin", "temp_max": "tempMax",
          "precip": "precip", "wind_scale_day": "windScaleDay", "uv_index": "uvIndex"}


class QWeatherProvider:
    def __init__(self, store: SnapshotStore, client: httpx.Client, settings: Settings):
        self.store, self.client, self.settings = store, client, settings
        self.key = settings.qweather_api_key.get_secret_value()
        self.host = settings.qweather_api_host.strip().lower()
        protect_http_logs(self.key)

    @property
    def configured(self):
        return bool(self.settings.qweather_enabled and self.key and re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", self.host))

    def coordinate_gap(self, place_id, day, *, persist=True):
        return self.store.query("qweather", "weather_daily", {"place_id": place_id, "date": day.isoformat()},
                                SOURCE, timedelta(0), lambda: failure("empty", "coordinate_unavailable"), persist=persist)

    def qweather_daily(self, lon: float, lat: float, day: date) -> ProviderResult:
        params = {"lon": f"{lon:.2f}", "lat": f"{lat:.2f}", "date": day.isoformat(), "api_host": self.host}
        return self.store.query("qweather", "weather_daily", params, SOURCE, timedelta(hours=3),
                                lambda: self.fetch(params), configured=self.configured)

    def fetch(self, params):
        payload = get_json(self.client, f"https://{self.host}/v7/weather/7d",
                           params={"location": f"{params['lon']},{params['lat']}"},
                           headers={"X-QW-Api-Key": self.key}, timeout=self.settings.provider_timeout_seconds)
        if isinstance(payload, Outcome):
            return payload
        if "code" not in payload:
            return failure("invalid_response", "missing_code")
        code = numeric_code(payload["code"])
        if code == "204":
            return Outcome("empty")
        if code != "200":
            return failure("rate_limited" if code == "429" else "upstream_error", code, code == "429")
        try:
            daily = payload["daily"]
            if not isinstance(daily, list) or any(not isinstance(row, dict) or "fxDate" not in row for row in daily):
                raise ValueError("invalid_daily")
            target = next((row for row in daily if row["fxDate"] == params["date"]), None)
            if target is None:
                return failure("out_of_range", "date_out_of_range")
            if any(target.get(key) is not None and not isinstance(target[key], (str, int, float)) for key in FIELDS.values()):
                raise ValueError("invalid_daily_field")
            return Outcome("ok", {name: target.get(key) for name, key in FIELDS.items()})
        except (KeyError, TypeError, ValueError):
            return failure("invalid_response", "invalid_daily")
