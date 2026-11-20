from datetime import date, timedelta
import json
from math import isfinite
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bianliang.config import Settings
from bianliang.providers.http import numeric_code, price_minor
from bianliang.providers.schemas import Outcome, ProviderResult, Source, failure
from bianliang.providers.security import redactor
from bianliang.providers.snapshots import SnapshotStore

SOURCE = Source(name="FlyAI", endpoint_path="/search-hotel")
COORDINATE_BASIS = "飞猪坐标与高德 POI 实测一致（2026-11-18，偏差 ≤12 米）"
DISPLAY_REFERENCE = "display_reference"
MAX_STDOUT = 2 * 1024 * 1024
REPO_ROOT = Path(__file__).resolve().parents[3]


def hotel_rows(payload):
    current = payload
    for _ in range(6):
        if isinstance(current, list):
            return current
        if not isinstance(current, dict):
            break
        key = next((key for key in ("hotels", "hotelList", "itemList", "items", "data", "result") if key in current), None)
        if key is None:
            break
        current = current[key]
    raise ValueError("hotel_list_missing")


def optional_number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def hotel_price(value):
    if isinstance(value, str):
        display = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        display = str(value)
    else:
        display = None
    plain = re.match(r"[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)(?![0-9.,])", (display or "").strip())
    try:
        amount = price_minor(plain.group(1)) if plain else None
    except ArithmeticError:
        amount = None
    return display, amount


def hotel_location(row):
    lon, lat = optional_number(row.get("longitude")), optional_number(row.get("latitude"))
    if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    coordinate_system = str(row.get("coordinateSystem") or "unknown").strip().lower().replace("-", "")
    if coordinate_system not in ("", "unknown", "gcj02", "wgs84"):
        return None
    return planning_location({"lon": lon, "lat": lat, "coordinate_system": coordinate_system or "unknown"})


def planning_location(location):
    if location.get("coordinate_system") == "unknown":
        return {**location, "coordinate_system": "gcj02"}
    return location


def booking_url(value):
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return None
    try:
        parts = urlsplit(value)
        return value if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password else None
    except ValueError:
        return None


def parse_hotel(row):
    if not isinstance(row, dict) or not isinstance(row.get("shId"), (str, int)) or isinstance(row.get("shId"), bool):
        raise ValueError("hotel_id_missing")
    if not str(row["shId"]).strip() or not isinstance(row.get("name"), str) or not row["name"].strip():
        raise ValueError("hotel_name_missing")
    display, amount = hotel_price(row.get("price"))
    address, rating = row.get("address"), optional_number(row.get("rate"))
    hotel = {"hotel_id": f"flyai:{row['shId']}", "name": row["name"],
            "address": address if isinstance(address, str) and address.strip() else None,
            "price_display": display, "price_minor": amount, "location": hotel_location(row),
            "rating": rating if rating is not None and rating >= 0 else None}
    if hotel["location"] and hotel["location"]["coordinate_system"] == "gcj02":
        hotel["coordinate_basis"] = COORDINATE_BASIS
    if (link := booking_url(row.get("detailUrl"))) is not None:
        hotel["booking_url"] = link
    if (stars := optional_number(row.get("star"))) is not None and 0 < stars <= 5:
        hotel["stars"] = stars
    if amount is not None:
        hotel["price_basis"] = DISPLAY_REFERENCE
        if row.get("priceBasis") == "room_night" and re.fullmatch(r"[¥￥]?\s*[0-9]+(?:\.[0-9]{1,2})?", display.strip()):
            hotel["price_basis"] = "room_night"
    return hotel


def cli_outcome(stdout, returncode):
    if len(stdout) > MAX_STDOUT:
        return failure("invalid_response", "stdout_too_large")
    try:
        payload = json.loads(stdout)
    except (ValueError, UnicodeError):
        return failure("invalid_response", "invalid_json")
    if isinstance(payload, dict):
        code = numeric_code(payload.get("code", payload.get("statusCode", payload.get("status", "200"))))
        if code == "429":
            return failure("rate_limited", code, True)
        if code.isdigit() and 500 <= int(code) <= 599:
            return failure("unavailable", "cli_5xx", True)
        if returncode or payload.get("success") is False or payload.get("error") or code not in ("0", "200"):
            return failure("upstream_error", code if code not in ("0", "200") else "cli_error")
    elif returncode:
        return failure("upstream_error", "cli_error")
    try:
        rows = hotel_rows(payload)
    except ValueError:
        return failure("invalid_response", "invalid_hotels")
    if not rows:
        return Outcome("empty")
    hotels = []
    for row in rows:
        try:
            hotels.append(parse_hotel(row))
        except ValueError:
            continue
    if not hotels:
        return failure("invalid_response", "invalid_hotels")
    return Outcome("ok", {"hotels": hotels, "dropped": len(rows) - len(hotels), "price_basis": DISPLAY_REFERENCE,
                          "booked": False, "occupancy_verified": False})


class FlyAIProvider:
    def __init__(self, store: SnapshotStore, settings: Settings, *, runner=subprocess.run):
        self.store, self.settings, self.runner = store, settings, runner
        self.key = settings.flyai_api_key.get_secret_value()
        path = Path(settings.flyai_cli_path)
        self.cli_path = settings.flyai_cli_path if path.is_absolute() else str(REPO_ROOT / path)
        redactor.register(self.key)

    @property
    def configured(self):
        return bool(self.settings.flyai_enabled and self.key and self.settings.flyai_cli_path
                    and Path(self.cli_path).is_file() and shutil.which("node"))

    def flyai_hotel_search(self, check_in: date, check_out: date, adults: int, max_price=None) -> ProviderResult:
        if check_out <= check_in or adults < 1:
            raise ValueError("invalid_hotel_conditions")
        params = {"destination": "开封", "check_in": check_in.isoformat(), "check_out": check_out.isoformat(),
                  "adults": adults, "max_price": format(max_price, ".2f") if max_price is not None else None}
        configured = self.configured
        if configured:
            today = self.store.now().astimezone(ZoneInfo("Asia/Shanghai")).date()
            if check_in < today:
                params["query_date"] = today.isoformat()
                return self.store.query("flyai", "hotel_search", params, SOURCE, timedelta(0),
                                        lambda: failure("out_of_range", "check_in_in_past"))
        return self.store.query("flyai", "hotel_search", params, SOURCE, timedelta(minutes=3),
                                lambda: self.fetch(params), configured=configured)

    def fetch(self, params):
        args = ["node", self.cli_path, "search-hotel", "--dest-name", "开封",
                "--check-in-date", params["check_in"], "--check-out-date", params["check_out"]]
        if params["max_price"] is not None:
            args.extend(["--max-price", params["max_price"]])
        try:
            process = self.runner(args, env={"PATH": os.environ.get("PATH", ""), "FLYAI_API_KEY": self.key},
                                  capture_output=True, timeout=12, check=False)
            return cli_outcome(process.stdout, process.returncode)
        except subprocess.TimeoutExpired:
            return failure("timeout", "timeout", True)
        except FileNotFoundError:
            return failure("not_configured", "cli_missing")
        except OSError:
            return failure("unavailable", "cli_unavailable", True)
