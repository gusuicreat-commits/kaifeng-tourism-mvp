from datetime import time, timedelta
from functools import partial
import logging
import re
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event, select

from bianliang.jobs.errors import JobInterrupted
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import Location
from bianliang.planning.prepare import Preparation
from bianliang.planning.route_progress import RouteProgressReporter
from bianliang.planning.handler import PlanningTiming
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.worker import Worker
from bianliang.planning.handler import make_handler, trip_station_points
from bianliang.providers.amap import PUBLIC_STATION_POINTS, PUBLIC_STATIONS, AmapTransferProvider, station_points
from bianliang.providers.models import ProviderSnapshot
from bianliang.workspace.models import Trip
from bianliang.workspace.purge import deletion_preview, purge_trip
from tests.planning_helpers import DAY, document, enqueue, worker
from tests.provider_helpers import PROVIDER_NOW, SECRET, success_response
from tests.test_providers import providers  # noqa: F401
from tests.test_providers_planning import locate_catalog


def location(identity, longitude, *, public=True):
    return Location(loc_id=identity, place_id=identity if public else None, label=identity,
                    lon=longitude, lat=34.8, coordinate_system="gcj02")


def test_timing_separates_route_batches_and_accumulates_solves(monkeypatch, caplog):
    now = [0.0]
    monkeypatch.setattr("bianliang.planning.handler.monotonic", lambda: now[0])
    caplog.set_level(logging.INFO, logger="bianliang.planning.handler")
    timing = PlanningTiming()
    now[0] = 1.0
    timing.route_progress(1, 2, 0, 5)
    now[0] += 2.0
    timing.route_progress(1, 2, 5, 5)
    with timing.solving():  # Provisional solve during preparation
        now[0] += 3.0
    timing.route_progress(2, 2, 0, 2)
    now[0] += 4.0
    timing.route_progress(2, 2, 2, 2)
    now[0] += 1.5
    timing.prepared()
    for seconds in (2.0, 5.0):  # Main solve and alternative comparisons
        with timing.solving():
            now[0] += seconds
    timing.log(SimpleNamespace(job_id=7, kind="initial"))
    assert caplog.messages == ["planning_timing job_id=7 kind=initial total_s=18.5 prepare_s=2.5 segments=7 "
                               "network_queries=0 trip_cache_hits=0 public_cache_hits=0 route_s=6.0 solve_s=10.0"]


def test_two_owners_share_only_catalog_legs_and_keep_them_after_deletion(
        planning_sessions, db_session, providers, caplog):
    locate_catalog(db_session)
    endpoint = {"source": "map_pick", "label": "游客选择的起点", "lon": 114.377123, "lat": 34.811456,
                "coordinate_system": "gcj02"}
    choices = [("place:park", "must"), ("place:otherpark", "must")]
    caplog.set_level(logging.INFO, logger="bianliang.planning.handler")

    def run(owner, trip_id=None):
        with planning_sessions.begin() as session:
            job = enqueue(session, choices, document(start_point=endpoint) if trip_id is None else None,
                          owner=owner, trip_id=trip_id)
        service = providers(trip_id=job.trip_id)
        transfers = AmapTransferProvider(service.amap, departure_time=time(9))
        before = len(providers.calls)
        assert worker(planning_sessions, provider=transfers).run_once(job_id=job.job_id)
        with planning_sessions() as session:
            assert session.get(PlanningJob, job.job_id).business_result == "feasible"
            frozen = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        requests = providers.calls[before:]
        messages = [r.getMessage() for r in caplog.records if r.name == "bianliang.planning.handler"
                    and str(job.job_id) in r.getMessage()]
        message, = messages
        queries, trip_hits, public_hits = service.amap.route_counts()
        assert re.fullmatch(
            rf"planning_timing job_id={job.job_id} kind=initial total_s=\d+\.\d prepare_s=\d+\.\d "
            rf"segments={len(frozen['transfers'])} network_queries={len(requests)} trip_cache_hits={trip_hits} "
            rf"public_cache_hits={public_hits} route_s=\d+\.\d solve_s=\d+\.\d", message)
        assert all(value not in message for value in (endpoint["label"], "114.377123", "34.811456", "otherpark"))
        assert queries == len(requests)
        return job.trip_id, frozen["transfers"], requests, (trip_hits, public_hits)

    trip_a, first, cold, first_hits = run("owner-a")
    trip_b, second, mixed, second_hits = run("owner-b")
    assert len(first) == len(second) == len(cold)
    assert first_hits == (0, 0)
    private_ids, public_ids = set(), set()
    for a, b in zip(first, second):
        assert (a["from_loc"], a["to_loc"], a["mode"], a["minutes"]) == (b["from_loc"], b["to_loc"], b["mode"], b["minutes"])
        identity = UUID(a["source_ref"]["snapshot_id"])
        if a["from_loc"].startswith("coordinates:"):
            private_ids.add(identity)
            assert a["source_ref"]["snapshot_id"] != b["source_ref"]["snapshot_id"]
        else:
            public_ids.add(identity)
            assert a == b
    assert public_ids and len(mixed) == len(private_ids) > 0
    assert second_hits == (0, len(public_ids))
    assert all(r.url.params["origin"] == "114.377123,34.811456" for r in mixed)
    assert {row.snapshot_id for row in db_session.scalars(select(ProviderSnapshot).where(
        ProviderSnapshot.trip_id == trip_a))} == private_ids
    trip = db_session.get(Trip, trip_a)
    assert deletion_preview(db_session, trip)["private_query_count"] == len(private_ids)
    purge_trip(db_session, trip)
    remaining = set(db_session.scalars(select(ProviderSnapshot.snapshot_id)))
    assert public_ids <= remaining and not remaining & private_ids
    _, after_purge, warm, warm_hits = run("owner-b", trip_b)
    assert after_purge == second and warm == []
    assert warm_hits == (len(private_ids), len(public_ids))


def test_fully_cached_day_uses_one_select_and_only_progress_heartbeats(db_session, providers, monkeypatch):
    trip = Trip(owner_ref="test-owner")
    db_session.add(trip)
    db_session.flush()
    points = [location(f"place-{i}", 114.33 + i * .006, public=i != 0) for i in range(7)]
    modes = ["drive", "taxi", "transit"]
    # A no-route result stays in the comparison too, including the original failure references.
    def upstream(request):
        if request.url.params["destination"] == "114.348000,34.800000":
            return httpx.Response(200, json={"status": "1", "route": {"paths": [], "transits": []}})
        return success_response(request)

    should_stop = Mock(return_value=False)
    heartbeat = Mock()
    def before_query():
        if should_stop():
            raise JobInterrupted()
        heartbeat()

    def run(*, prefetch):
        service = providers(upstream, trip_id=trip.trip_id)
        provider = AmapTransferProvider(service.amap, departure_time=time(9), before_query=before_query)
        if not prefetch:
            provider = SimpleNamespace(estimate=provider.estimate)
        prep = Preparation("comparison", [], document(transport_modes=modes), [], DAY, {}, provider)
        prep.locations = {point.loc_id: point for point in points}
        prep.activities = [SimpleNamespace(loc_id=p.loc_id, parent_activity_id=None, kind="visit", satisfies_items=[p.loc_id])
                           for p in points[1:-1]]
        progress = partial(RouteProgressReporter(heartbeat), 1, 1)
        prep.transfer_estimates(points[0], points[-1], progress)
        return prep.transfers, prep.gaps

    monkeypatch.setattr("bianliang.planning.route_progress.monotonic", lambda: 1.0)
    run(prefetch=False)
    reference = run(prefetch=False)
    assert reference[0] and reference[1]
    should_stop.reset_mock()
    heartbeat.reset_mock()
    before = len(providers.calls)
    statements = []
    def count_select(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith("SELECT") and "FROM provider_snapshots" in sql:
            statements.append(sql)

    connection = db_session.get_bind()
    event.listen(connection, "before_cursor_execute", count_select)
    try:
        actual = run(prefetch=True)
    finally:
        event.remove(connection, "before_cursor_execute", count_select)
    assert actual == reference
    assert len(providers.calls) == before
    assert len(statements) == 1 and "ANY" in statements[0]
    should_stop.assert_not_called()
    segments = len(actual[0]) + len(actual[1])
    assert segments >= 30
    assert [call.kwargs["progress"]["done"] for call in heartbeat.call_args_list] == list(range(0, segments + 1, 10))


def test_cold_prefetch_asks_the_database_once_and_remembers_new_quotes(db_session, providers):
    # 12-08 review: keys the batch found nothing for were looked up again one by one before being fetched.
    trip = Trip(owner_ref="cold")
    db_session.add(trip)
    db_session.flush()
    provider = AmapTransferProvider(providers(trip_id=trip.trip_id).amap, departure_time=time(9))
    points = [location(f"p{i}", 114.33 + i * .006, public=i != 0) for i in range(4)]
    legs = [(a, b, ["walk"]) for a in points for b in points if a is not b]
    statements = []
    def count_select(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith("SELECT") and "FROM provider_snapshots" in sql:
            statements.append(sql)

    connection = db_session.get_bind()
    event.listen(connection, "before_cursor_execute", count_select)
    try:
        provider.prefetch(legs, DAY)
        first = [provider.estimate(a, b, modes, DAY) for a, b, modes in legs]
        again = [provider.estimate(a, b, modes, DAY) for a, b, modes in legs]
    finally:
        event.remove(connection, "before_cursor_execute", count_select)
    assert len(statements) == 1
    assert again == first and len(providers.calls) == len(legs)


@pytest.mark.parametrize("prefetch", [False, True])
def test_same_coordinates_respect_scope_order_and_expiry(db_session, providers, prefetch):
    a, b = Trip(owner_ref="a"), Trip(owner_ref="b")
    db_session.add_all([a, b])
    db_session.flush()
    now = [PROVIDER_NOW]
    def routes(trip):
        return AmapTransferProvider(providers(now=lambda: now[0], trip_id=trip.trip_id).amap, departure_time=time(9))
    first, second = location("catalog-a", 114.33), location("catalog-b", 114.35)
    picked = first.model_copy(update={"loc_id": "coordinates:same", "place_id": None})
    legs = [(point, second, ["walk"]) for point in (picked, first)]
    # Both editions are created at the same instant. The existing UUID tie-breaker decides public reads.
    shared = routes(a).estimate(first, second, ["walk"], DAY)
    private = routes(b).estimate(picked, second, ["walk"], DAY)
    assert shared != private and len(providers.calls) == 2
    reader = routes(b)
    if prefetch:
        reader.prefetch(legs, DAY)
    latest = max((private, shared), key=lambda quote: quote.source_ref["snapshot_id"])
    assert reader.estimate(first, second, ["walk"], DAY) == latest
    assert reader.estimate(picked, second, ["walk"], DAY) == private
    assert routes(a).estimate(first, second, ["walk"], DAY) == shared
    assert len(providers.calls) == 2
    now[0] += timedelta(days=30)
    assert reader.estimate(first, second, ["walk"], DAY) not in (shared, private)
    assert len(providers.calls) == 3


@pytest.mark.parametrize("status", ["empty", "unavailable"])
def test_public_gap_ownership_and_deleted_trip_write_guard(db_session, providers, status):
    def upstream(request):
        return (httpx.Response(503) if status == "unavailable" else
                httpx.Response(200, json={"status": "1", "route": {"paths": []}}))

    trip = Trip(owner_ref="a")
    db_session.add(trip)
    db_session.flush()
    routes = AmapTransferProvider(providers(upstream, trip_id=trip.trip_id).amap, departure_time=time(9))
    a, b = location("a", 114.33), location("b", 114.35)
    gap = routes.estimate(a, b, ["walk"], DAY)
    failure, = gap.source_ref["failures"]
    row = db_session.get(ProviderSnapshot, UUID(failure["snapshot_id"]))
    # An empty answer can be reused and is shared; a failure stays with the trip that hit it and goes with it.
    assert row.status == status and row.trip_id == (None if status == "empty" else trip.trip_id)
    purge_trip(db_session, trip)
    with pytest.raises(JobInterrupted):
        routes.estimate(b, a, ["walk"], DAY)
    assert db_session.scalars(select(ProviderSnapshot.snapshot_id)).all() == ([row.snapshot_id] if status == "empty" else [])


def test_transit_shared_by_period_after_purge_and_until_expiry(db_session, providers):
    a, b = Trip(owner_ref="a"), Trip(owner_ref="b")
    db_session.add_all([a, b])
    db_session.flush()
    now = [PROVIDER_NOW]
    start, end = location("start", 114.33), location("end", 114.35)
    leg = (start, end, ["transit"])
    first = AmapTransferProvider(providers(trip_id=a.trip_id).amap, departure_time=time(9))
    quote = first.estimate(*leg, DAY)
    purge_trip(db_session, a)
    later = DAY + timedelta(days=2)
    night = later + timedelta(days=1)
    service = providers(trip_id=b.trip_id, now=lambda: now[0])
    reader = AmapTransferProvider(service.amap, departure_time=time(14, 30), departure_by_date={str(night): time(19, 30)})
    reader.prefetch([leg], later)
    assert reader.estimate(*leg, later).source_ref["snapshot_id"] == quote.source_ref["snapshot_id"]
    assert service.amap.route_counts() == (0, 0, 1) and len(providers.calls) == 1
    reader.prefetch([leg], night)
    evening = reader.estimate(*leg, night)
    assert evening.source_ref["snapshot_id"] != quote.source_ref["snapshot_id"]
    assert [r.url.params["time"] for r in providers.calls] == ["10:00", "20:00"]
    rows = db_session.scalars(select(ProviderSnapshot)).all()
    assert {r.params["period"] for r in rows} == {"daytime", "evening"}
    assert all(r.trip_id is None and set(r.params) == {"origin", "destination", "mode", "period"} for r in rows)
    now[0] += timedelta(days=7)
    assert reader.estimate(*leg, night).source_ref["snapshot_id"] != evening.source_ref["snapshot_id"]
    assert len(providers.calls) == 3


def test_transit_picked_point_is_private_even_at_catalog_coordinates(db_session, providers):
    a, b = Trip(owner_ref="a"), Trip(owner_ref="b")
    db_session.add_all([a, b])
    db_session.flush()
    picked, end = location("picked", 114.33, public=False), location("end", 114.35)
    for trip in (a, b):
        provider = AmapTransferProvider(providers(trip_id=trip.trip_id).amap, departure_time=time(9, 47))
        result = provider.estimate(picked, end, ["transit"], DAY)
        row = db_session.get(ProviderSnapshot, UUID(result.source_ref["snapshot_id"]))
        assert row.trip_id == trip.trip_id and row.valid_until - row.fetched_at == timedelta(days=1)
        assert row.params["date"] == str(DAY) and row.params["time"] == "09:30" and "period" not in row.params
    assert len(providers.calls) == 2
    purge_trip(db_session, a)
    assert db_session.scalars(select(ProviderSnapshot.trip_id)).all() == [b.trip_id]


def picked_point(label, lon, lat):
    return Location(loc_id=f"coordinates:gcj02:{lat}:{lon}", place_id=None, label=label, lon=lon, lat=lat,
                    coordinate_system="gcj02")


@pytest.mark.parametrize("mode", ["taxi", "walk", "transit"])
def test_station_legs_are_shared_across_trips_but_exits_stay_private(db_session, providers, mode):
    a, b = Trip(owner_ref="a"), Trip(owner_ref="b")
    db_session.add_all([a, b])
    db_session.flush()
    # What a visitor's pick from the "开封北站" / "开封站" buttons becomes: a coordinate point, not a catalog place.
    north, city = (picked_point(station.label, station.lon, station.lat) for station in PUBLIC_STATIONS)
    station_exit, end = picked_point("开封北站(出站口)", 114.261163, 34.839433), location("end", 114.35)
    shared_legs = [(north, end), (end, city), (north, city)]
    public_ids, counts = set(), []
    for trip in (a, b):
        service = providers(trip_id=trip.trip_id)
        provider = AmapTransferProvider(service.amap, departure_time=time(9, 47), public_points=PUBLIC_STATION_POINTS)
        provider.prefetch([(origin, destination, [mode]) for origin, destination in [*shared_legs, (station_exit, end)]], DAY)
        for origin, destination in shared_legs:
            row = db_session.get(ProviderSnapshot, UUID(provider.estimate(origin, destination, [mode], DAY).source_ref["snapshot_id"]))
            assert row.trip_id is None and "date" not in row.params and "time" not in row.params
            public_ids.add(row.snapshot_id)
        private = provider.estimate(station_exit, end, [mode], DAY)
        row = db_session.get(ProviderSnapshot, UUID(private.source_ref["snapshot_id"]))
        assert row.trip_id == trip.trip_id and row.params["date"] == str(DAY)
        counts.append(service.amap.route_counts())
    assert len(public_ids) == 3 and counts == [(4, 0, 0), (1, 0, 3)]
    purge_trip(db_session, a)
    rows = db_session.scalars(select(ProviderSnapshot)).all()
    assert {row.snapshot_id for row in rows if row.trip_id is None} == public_ids
    assert [row.trip_id for row in rows if row.trip_id is not None] == [b.trip_id]


NORTH_STATION = {"label": "开封北站", "lon": 114.261641, "lat": 34.839203, "coordinate_system": "gcj02",
                 "source": "amap_poi", "poi_id": "B017A0N31O"}


CITY_STATION = {"label": "开封站", "lon": 114.354785, "lat": 34.771811, "coordinate_system": "gcj02",
                "source": "amap_poi", "poi_id": "B017A00TFZ"}
NORTH_PICK = {"label": "地图选点", "lon": 114.261641, "lat": 34.839203, "coordinate_system": "gcj02", "source": "map_pick"}
NORTH = frozenset({(114.261641, 34.839203)})


def night(place):
    return {"overnights": [{"night_date": str(DAY), "kind": "user_booked", "place": place}]}


def test_station_points_need_the_station_poi_and_nothing_else_at_that_point():
    assert station_points(document(start_point=NORTH_STATION, end_point=CITY_STATION)) == PUBLIC_STATION_POINTS
    assert station_points(document(start_point={**CITY_STATION, "poi_id": "B017A0N31O"})) == frozenset()
    assert station_points(document()) == frozenset()
    # Lodging chosen as the station POI counts like a start or end.
    assert station_points(document(), night(NORTH_STATION)) == NORTH
    # The planner merges locations at the same point: anything else there keeps the whole point private.
    assert station_points(document(start_point=NORTH_STATION, end_point=NORTH_PICK)) == frozenset()
    assert station_points(document(start_point=NORTH_STATION, end_point={**NORTH_STATION, "poi_id": "B0H6ZCU17G"})) == frozenset()
    assert station_points(document(start_point=NORTH_STATION), night({**NORTH_PICK, "label": "旅馆"})) == frozenset()
    assert station_points(document(end_point=NORTH_STATION), {"anchor": {**NORTH_PICK, "time": "10:00"}}) == frozenset()
    # Elsewhere, or a catalog place routed by its own record, changes nothing.
    assert station_points(document(start_point=NORTH_STATION, end_point={**NORTH_PICK, "lon": 114.2616414})) == NORTH
    assert station_points(document(start_point=NORTH_STATION), night({**NORTH_PICK, "place_id": "cafe"})) == NORTH


def test_trip_station_points_check_lodging_and_the_replan_context():
    def snapshot(lodging=None, **replan):
        return SimpleNamespace(requirement_document=document(start_point=NORTH_STATION), lodging_snapshot=lodging or {},
                               context={"replan": replan} if replan else {})

    assert trip_station_points(snapshot()) == NORTH
    assert trip_station_points(snapshot(night(NORTH_PICK))) == frozenset()
    day = {"date": str(DAY), "start": NORTH_PICK, "end": None, "activities": []}
    for replan in ({"base": {"days": [day]}}, {"base_document": document(end_point=NORTH_PICK)},
                   {"scope": {"anchor": {**NORTH_PICK, "time": "10:00"}}}):
        assert trip_station_points(snapshot(**replan)) == frozenset()
    # The frozen facts are catalog data, not the trip's places.
    assert trip_station_points(snapshot(base_preparation={"anchor": NORTH_PICK})) == NORTH


@pytest.mark.parametrize("pick, end, shared", [
    ({}, None, True),
    ({"source": "map_pick", "poi_id": None}, None, False),  # The same point picked on the map
    ({"poi_id": "B0H6ZCU17G"}, None, False),  # Another POI at the same point
    ({"lon": 114.2616414}, None, False),  # Off by less than the six decimals a route query keeps
    ({}, NORTH_PICK, False),  # Ends at a map pick on exactly that point: the planner sees one location there
])
def test_planning_shares_station_legs_only_for_the_station_poi(
        planning_sessions, db_session, providers, monkeypatch, pick, end, shared):
    from bianliang.planning import handler

    locate_catalog(db_session)
    monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", SECRET)
    monkeypatch.setattr(handler, "ProviderService", lambda store, **kwargs: providers(trip_id=store.trip_id))
    start = {key: value for key, value in {**NORTH_STATION, **pick}.items() if value is not None}
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")],
                      document(start_point=start, transport_modes=["taxi"], **({"end_point": end} if end else {})))
    # The whole trip is checked (lodging and a replan's context too: test_trip_station_points_check_...).
    checked = []
    monkeypatch.setattr(handler, "trip_station_points",
                        lambda snapshot: checked.append(snapshot.input_snapshot_id) or trip_station_points(snapshot))
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler())
    assert Worker(planning_sessions, handlers=handlers).run_once(job_id=job.job_id)
    rows = db_session.scalars(select(ProviderSnapshot).where(ProviderSnapshot.capability == "route")).all()
    station = [row for row in rows if row.params["origin"] == "114.261641,34.839203"]
    assert station and all(row.trip_id == (None if shared else job.trip_id) for row in station)
    assert checked == [job.input_snapshot_id]


@pytest.mark.parametrize("status", ["empty", "unavailable", "rate_limited"])
def test_transit_only_shares_reusable_answers(db_session, providers, monkeypatch, status):
    monkeypatch.setattr("bianliang.providers.amap.RETRY_DELAYS", ())
    def upstream(request):
        if status == "empty":
            return httpx.Response(200, json={"status": "1", "route": {"transits": []}})
        return httpx.Response(503 if status == "unavailable" else 429)

    a, b = Trip(owner_ref="a"), Trip(owner_ref="b")
    db_session.add_all([a, b])
    db_session.flush()
    leg = (location("a", 114.33), location("b", 114.35), ["transit"])
    first = AmapTransferProvider(providers(upstream, trip_id=a.trip_id).amap, departure_time=time(9))
    failure, = first.estimate(*leg, DAY).source_ref["failures"]
    identity = UUID(failure["snapshot_id"])
    row = db_session.get(ProviderSnapshot, identity)
    assert row.status == status and row.trip_id == (None if status == "empty" else a.trip_id)
    purge_trip(db_session, a)
    assert db_session.scalars(select(ProviderSnapshot.snapshot_id)).all() == ([identity] if status == "empty" else [])
    reader = AmapTransferProvider(providers(trip_id=b.trip_id).amap, departure_time=time(14))
    result = reader.estimate(*leg, DAY)
    if status == "empty":
        assert result.source_ref["failures"] == [failure] and len(providers.calls) == 1
    else:
        assert result.mode == "transit" and len(providers.calls) == 2
