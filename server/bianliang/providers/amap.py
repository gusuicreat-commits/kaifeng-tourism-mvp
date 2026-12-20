from datetime import date, time, timedelta
from decimal import ROUND_CEILING
from random import uniform
from time import sleep
from zoneinfo import ZoneInfo

import httpx

from bianliang.config import Settings
from bianliang.planner.contract import Location
from bianliang.planning.transfers import TAXI_WAIT_MIN, Estimate, Gap
from bianliang.providers.coordinates import gcj02_point
from bianliang.providers.http import amap_limiter, get_json, number, numeric_code, price_minor
from bianliang.providers.schemas import Mode, Outcome, ProviderResult, Source, failure
from bianliang.providers.security import protect_http_logs
from bianliang.providers.snapshots import SnapshotStore

PATHS = {"walk": "/v5/direction/walking", "drive": "/v5/direction/driving",
         "taxi": "/v5/direction/driving", "transit": "/v5/direction/transit/integrated"}
RATE_CODES = {"10003", "10004", "10014", "10019", "10020", "10021", "10044"}
RETRY_DELAYS = (0.5, 1.2)
NOTE = "交通耗时为参考估计；道路拥堵不等于景区排队。"
TRANSIT_NOTE = NOTE + "公交耗时按常规时段估算，发车以现场为准。"
TRANSIT_TIMES = {"daytime": "10:00", "evening": "20:00"}
REGEO_PATH = "/v3/geocode/regeo"


def route_source(mode):
    return Source(name="高德地图", endpoint_path=PATHS[mode])


def point_text(point):
    return f"{point[0]:.6f},{point[1]:.6f}" if point is not None else None


def route_parameters(origin, destination, mode, day, departure, *, public=False):
    leg = {"origin": point_text(origin), "destination": point_text(destination), "mode": mode}
    if public:
        params = leg.copy()
        if mode == "transit":
            params["period"] = "daytime" if 6 <= departure.hour < 19 else "evening"
    else:
        bucket = departure.replace(minute=departure.minute//30*30, second=0, microsecond=0).strftime("%H:%M")
        params = {**leg, "date": day.isoformat(), "time": bucket if mode != "walk" else None}
    if origin is None or destination is None:
        return params, params, timedelta(0)
    cache_params = params if mode == "transit" else leg
    if public:
        ttl = timedelta(days=30 if mode == "walk" else 7)
    else:
        ttl = timedelta(days=7 if mode == "walk" else 1)
    return params, cache_params, ttl


# The two railway stations as Amap returns them for the endpoint buttons "开封北站" / "开封站" (checked 2026-12-20
# against visitors' saved endpoints: 230 of 239 station endpoints were these two POIs). A trip location chosen as
# exactly this POI at exactly this point is public like a catalog place: its legs are shared across trips and
# pre-filled daily (see station_points for the rule). A map pick, another POI (exit, entrance, bus stop) or any other
# coordinate stays private to the trip. If Amap moves a POI, new picks stop matching and simply stay private.
STATION_POIS = {
    "B017A0N31O": ("开封北站", 114.261641, 34.839203),
    "B017A00TFZ": ("开封站", 114.354785, 34.771811),
}
PUBLIC_STATIONS = tuple(
    Location(loc_id=f"station:{poi_id}", place_id=None, label=label, lon=lon, lat=lat, coordinate_system="gcj02")
    for poi_id, (label, lon, lat) in STATION_POIS.items())
PUBLIC_STATION_POINTS = frozenset((lon, lat) for _, lon, lat in STATION_POIS.values())


def station_points(*sources):
    """Station points this trip chose as the station POI, so legs there are shared like a catalog place's.

    sources are the trip's own inputs (requirement document, lodging, a replan's frozen itinerary and scope); every
    location in them is checked: start, end, each night's lodging, a replan's current position. The planner treats
    locations at the same point as one, so a station point counts only when a location there is exactly the station
    POI (source amap_poi, its POI ID, the pinned GCJ-02 point) and no other location in the trip sits at that point.
    Locations with a catalog place_id are routed as that place and do not count either way.
    """
    chosen, other = set(), set()

    def visit(node):
        if isinstance(node, list):
            for child in node:
                visit(child)
            return
        if not isinstance(node, dict):
            return
        lon, lat = node.get("lon"), node.get("lat")
        if not node.get("place_id") and all(type(number) in (int, float) for number in (lon, lat)):
            point = gcj02_point(lon, lat, node.get("coordinate_system"))
            if point in PUBLIC_STATION_POINTS:
                poi_id = node.get("poi_id")
                station = STATION_POIS.get(poi_id) if isinstance(poi_id, str) else None
                exact = (node.get("source") == "amap_poi" and node.get("coordinate_system") == "gcj02"
                         and station is not None and station[1:] == point)
                (chosen if exact else other).add(point)
        for child in node.values():
            visit(child)

    for source in sources:
        visit(source)
    return frozenset(chosen - other)


def route_points(origin, destination, public_points=frozenset()):
    """Both ends in GCJ-02, and whether the leg is public: each end a catalog place or one of public_points."""
    first = gcj02_point(origin.lon, origin.lat, origin.coordinate_system)
    second = gcj02_point(destination.lon, destination.lat, destination.coordinate_system)

    def public(location, point):
        return bool(location.place_id) or (point is not None and point in public_points)

    return first, second, public(origin, first) and public(destination, second)


def shared_leg(catalog_leg, mode):
    return catalog_leg


def cost(amount=None, *, unit="vehicle"):
    return {"amount_minor": amount, "unit": unit, "known": amount is not None}


def route_option(path, *, unit="vehicle", fare=None):
    duration = number(path["cost"]["duration"])
    return {"minutes": int((duration/60).to_integral_value(rounding=ROUND_CEILING)),
            "distance_m": int(number(path["distance"])), "cost": cost(price_minor(fare), unit=unit)}


class AmapProvider:
    def __init__(self, store: SnapshotStore, client: httpx.Client, settings: Settings, *, limiter=None):
        self.store, self.client, self.settings = store, client, settings
        self.key = settings.amap_web_service_key.get_secret_value()
        self.limiter = limiter if limiter is not None else amap_limiter(settings.amap_qps)
        self.route_requests = 0
        protect_http_logs(self.key)

    def route_counts(self):
        return self.route_requests, self.store.trip_route_hits, self.store.public_route_hits

    def request(self, path, params, *, before_send=None, before_retry=None):
        outcome = self.request_once(path, params, before_send=before_send)
        for delay in RETRY_DELAYS:
            if (not isinstance(outcome, Outcome) or outcome.status != "rate_limited"
                    or outcome.error is None or not outcome.error.retryable):
                break
            self.wait_for_retry(delay + uniform(0, 0.1), before_retry)
            outcome = self.request_once(path, params, before_send=before_retry)
        return outcome

    @staticmethod
    def wait_for_retry(delay, check_stop):
        if check_stop is None:
            sleep(delay)
            return
        while delay > 0:
            check_stop()
            interval = min(delay, 0.1)
            sleep(interval)
            delay -= interval

    def request_once(self, path, params, *, before_send=None):
        self.limiter.acquire()
        if before_send is not None:
            before_send()
        if path in PATHS.values():
            self.route_requests += 1
        payload = get_json(self.client, "https://restapi.amap.com" + path,
                           params={**params, "key": self.key}, timeout=self.settings.provider_timeout_seconds)
        if isinstance(payload, Outcome):
            return payload
        if "status" not in payload:
            return failure("invalid_response", "missing_status")
        if payload["status"] != "1":
            code = numeric_code(payload.get("infocode"))
            return failure("rate_limited" if code in RATE_CODES else "upstream_error", code, code in RATE_CODES)
        return payload

    def coordinate_gap(self, capability, params, source, *, public=False):
        return self.store.query("amap", capability, params, source, timedelta(0),
                                lambda: failure("empty", "coordinate_unavailable"), public=public)

    def route(self, origin, destination, mode: Mode, day: date, departure: time, *, public=False,
              before_send=None, before_retry=None) -> ProviderResult:
        params, cache_params, ttl = route_parameters(origin, destination, mode, day, departure, public=public)
        if origin is None or destination is None:
            return self.coordinate_gap("route", params, route_source(mode), public=public)
        return self.store.query("amap", "route", params, route_source(mode), ttl,
                                lambda: self.fetch_route(params, before_send=before_send, before_retry=before_retry),
                                configured=bool(self.key),
                                cache_params=cache_params, public=public)

    def fetch_route(self, params, *, before_send=None, before_retry=None):
        mode = params["mode"]
        query = {"origin": params["origin"], "destination": params["destination"], "show_fields": "cost"}
        if mode == "transit":
            query.update(city1="410200", city2="410200")
            if "period" in params:
                today = self.store.now().astimezone(ZoneInfo("Asia/Shanghai")).date()
                query.update(date=today.isoformat(), time=TRANSIT_TIMES[params["period"]])
            else:
                query.update(date=params["date"], time=params["time"])
        payload = self.request(PATHS[mode], query, before_send=before_send, before_retry=before_retry)
        if isinstance(payload, Outcome):
            return payload
        try:
            route = payload["route"]
            paths = route["transits" if mode == "transit" else "paths"]
            if not isinstance(paths, list):
                raise ValueError("paths_not_list")
            if not paths:
                return Outcome("empty")
            options = [route_option(path, unit="person" if mode in ("walk", "transit") else "vehicle",
                                    fare=path["cost"].get("transit_fee") if mode == "transit" else None)
                       for path in paths]
            fastest = min(options, key=lambda row: (row["minutes"], row["distance_m"]))
            if mode in ("drive", "taxi"):
                fare = route.get("taxi_cost", route.get("taxi_costs"))
                modes = {"drive": fastest, "taxi": {**fastest, "cost": cost(price_minor(fare))}}
            else:
                modes = {mode: fastest}
            return Outcome("ok", {"modes": modes, "note": TRANSIT_NOTE if "period" in params else NOTE})
        except (KeyError, TypeError, ValueError, OverflowError):
            return failure("invalid_response", "invalid_route")

    def amap_poi_search(self, keywords: str, city="开封", *, persist=True) -> ProviderResult:
        params = {"keywords": keywords.strip(), "city": city.strip(), "limit": 10}
        source = Source(name="高德地图", endpoint_path="/v5/place/text")
        return self.store.query("amap", "poi_search", params, source, timedelta(days=1),
                                lambda: self.fetch_pois(params), configured=bool(self.key), persist=persist)

    def regeo(self, lon: float, lat: float, *, persist=True) -> ProviderResult:
        params = {"location": point_text((lon, lat)), "coordinate_system": "gcj02"}
        return self.store.query("amap", "regeo", params, Source(name="高德地图", endpoint_path=REGEO_PATH),
                                timedelta(days=1), lambda: self.fetch_regeo(params["location"]),
                                configured=bool(self.key), persist=persist)

    def fetch_regeo(self, location: str) -> Outcome:
        payload = self.request(REGEO_PATH, {"location": location, "extensions": "all"})
        if isinstance(payload, Outcome):
            return payload
        result = payload.get("regeocode")
        if result is None or result == []:
            return Outcome("empty")
        if not isinstance(result, dict):
            return failure("invalid_response", "invalid_regeo")
        address = result.get("formatted_address")
        if address is None or address == [] or isinstance(address, str) and not address.strip():
            return Outcome("empty")
        if not isinstance(address, str):
            return failure("invalid_response", "invalid_regeo")
        data = {"formatted_address": address.strip()}
        pois = result.get("pois")
        if isinstance(pois, list):
            nearest = []
            for poi in pois:
                if not isinstance(poi, dict):
                    continue
                name, identity = poi.get("name"), poi.get("id")
                if not all(isinstance(value, str) and value.strip() for value in (name, identity)):
                    continue
                try:
                    distance = number(poi.get("distance"))
                except ValueError:
                    distance = float("inf")
                nearest.append((distance, name, identity))
            if nearest:
                _, name, identity = min(nearest, key=lambda candidate: candidate[0])
                data["nearest_poi"] = {"name": name, "poi_id": identity}
        return Outcome("ok", data)

    def fetch_pois(self, params):
        payload = self.request("/v5/place/text", {"keywords": params["keywords"], "region": params["city"],
                                                "city_limit": "true", "page_size": "10", "page_num": "1"})
        if isinstance(payload, Outcome):
            return payload
        try:
            pois = payload["pois"]
            if not isinstance(pois, list):
                raise ValueError("pois_not_list")
            candidates = []
            for poi in pois[:10]:
                coordinates = poi.get("location")
                location = None
                if coordinates:
                    lon, lat = map(float, coordinates.split(","))
                    point = gcj02_point(lon, lat, "gcj02")
                    if point is None:
                        raise ValueError("invalid_location")
                    location = {"lon": point[0], "lat": point[1], "coordinate_system": "gcj02"}
                if not isinstance(poi["name"], str) or not poi["name"].strip() or not isinstance(poi["id"], str):
                    raise ValueError("invalid_poi")
                candidates.append({"name": poi["name"], "address": poi.get("address") or None,
                                   "location": location, "poi_id": poi["id"], "type": poi.get("type") or None})
            return Outcome("ok", candidates) if candidates else Outcome("empty")
        except (KeyError, TypeError, ValueError, AttributeError):
            return failure("invalid_response", "invalid_pois")


class AmapTransferProvider:
    def __init__(self, amap: AmapProvider, *, departure_time: time, before_query=None, departure_by_date=None,
                 public_points=frozenset()):
        self.amap, self.departure_time = amap, departure_time
        # Station points this trip chose as the station POIs (station_points); their legs are public.
        self.public_points = public_points
        self.before_query = before_query
        self.departure_by_date = departure_by_date or {}

    def prefetch(self, legs, day):
        # Offline replay providers expose route() only.
        if not isinstance(self.amap, AmapProvider) or not self.amap.key:
            return
        departure = self.departure_by_date.get(str(day), self.departure_time)
        keys = set()
        for origin, destination, modes in legs:
            first, second, public = route_points(origin, destination, self.public_points)
            if first is None or second is None:
                continue
            for mode in modes:
                if mode in PATHS and not (mode == "taxi" and "drive" in modes):
                    shared = shared_leg(public, mode)
                    _, cache_params, _ = route_parameters(first, second, mode, day, departure, public=shared)
                    keys.add((self.amap.store.cache_key(cache_params), shared))
        self.amap.store.prefetch_routes(keys)

    def estimate(self, origin: Location, destination: Location, modes: list[str], day: date) -> Estimate | Gap:
        departure = self.departure_by_date.get(str(day), self.departure_time)
        first, second, public = route_points(origin, destination, self.public_points)
        if first is None or second is None:
            result = self.amap.route(first, second, "walk", day, departure, public=public)
            return Gap("coordinate_unavailable", {"snapshot_id": str(result.snapshot_id)})
        estimates, failures = {}, []
        requested = list(dict.fromkeys(modes))
        for mode in requested:
            if mode not in PATHS:
                failures.append({"mode": mode, "status": "unavailable", "reason": "mode_unsupported"})
                continue
            if mode == "taxi" and "drive" in requested:
                continue
            result = self.amap.route(first, second, mode, day, departure, public=shared_leg(public, mode),
                                     before_send=self.before_query, before_retry=self.before_query)
            if result.status != "ok":
                affected = ["drive", "taxi"] if mode == "drive" and "taxi" in requested else [mode]
                failures.extend({"mode": item, "status": result.status, "snapshot_id": str(result.snapshot_id)} for item in affected)
                continue
            for item, estimate in result.data["modes"].items():
                if item in requested:
                    estimates[item] = {**estimate, "source_ref": str(result.snapshot_id)}
        reference = {"provider": "amap", "modes": estimates, "failures": failures,
                     "departure_time": departure.strftime("%H:%M"), "departure_basis": "day_window_start",
                     "note": TRANSIT_NOTE if "transit" in estimates else NOTE}
        if not estimates:
            return Gap("provider_unavailable", reference)
        minutes, _, mode_index = min(
            (estimate["minutes"] + (TAXI_WAIT_MIN if mode == "taxi" else 0), mode != "walk", requested.index(mode))
            for mode, estimate in estimates.items()
        )
        mode = requested[mode_index]
        reference["snapshot_id"] = estimates[mode]["source_ref"]
        if mode == "taxi":
            reference["taxi_wait_min"] = TAXI_WAIT_MIN
        return Estimate(minutes, mode, reference)
