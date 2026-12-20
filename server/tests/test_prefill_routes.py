from datetime import timedelta, time
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from bianliang.content import models as content
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import Location
from bianliang.providers.amap import PUBLIC_STATIONS, route_parameters, route_points
from bianliang.providers.models import ProviderSnapshot
from bianliang.workspace.models import InterestSnapshot, Trip
from scripts import prefill_routes
from tests.planning_helpers import COMMON, DAY
from tests.provider_helpers import PROVIDER_NOW, route_payload, settings


@pytest.fixture(autouse=True)
def catalog_places_only(monkeypatch):
    # Most tests count legs between their own catalog places; the station tests put the two stations back.
    monkeypatch.setattr(prefill_routes, "PUBLIC_STATIONS", ())


@pytest.fixture
def sessions(db_session):
    return sessionmaker(
        bind=db_session.get_bind(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )


def add_place(session, identity, longitude=None, latitude=None, coordinate_system="gcj02",
              publish_status="published"):
    session.add(content.Place(
        publish_status=publish_status,
        place_id=identity,
        name=identity,
        place_type="scenic",
        longitude=longitude,
        latitude=latitude,
        coordinate_system=coordinate_system,
        **COMMON,
    ))


def add_planning_job(session, *, status, updated_at):
    trip = Trip(owner_ref="planner-gate")
    session.add(trip)
    session.flush()
    interests = InterestSnapshot(
        trip_id=trip.trip_id,
        basket_revision=0,
        entries=[],
        participating_groups=[],
    )
    session.add(interests)
    session.flush()
    planning_input = PlanningInputSnapshot(
        trip_id=trip.trip_id,
        interest_snapshot_id=interests.snapshot_id,
        requirement_revision_no=0,
        requirement_document={},
        expense_revision=0,
        fact_snapshot={},
    )
    session.add(planning_input)
    session.flush()
    job = PlanningJob(
        trip_id=trip.trip_id,
        input_snapshot_id=planning_input.input_snapshot_id,
        kind="initial",
        status=status,
        created_at=updated_at,
        updated_at=updated_at,
    )
    session.add(job)
    session.flush()
    return job


def provider_settings():
    return settings("", amap_qps=10000)


def client_for(calls, response=None):
    def handle(request):
        calls.append(request)
        if response is not None:
            return response(request)
        mode = "walk" if request.url.path.endswith("/walking") else "taxi"
        return httpx.Response(200, json=route_payload(mode))

    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("public,mode,days", [
    (True, "walk", 30),
    (True, "drive", 7),
    (True, "taxi", 7),
    (True, "transit", 7),
    (False, "walk", 7),
    (False, "drive", 1),
    (False, "taxi", 1),
    (False, "transit", 1),
])
def test_route_parameter_ttls_for_shared_and_private_legs(public, mode, days):
    _, _, ttl = route_parameters(
        (114.33, 34.80),
        (114.35, 34.80),
        mode,
        DAY,
        time(12, 0),
        public=public,
    )
    assert ttl == timedelta(days=days)


def test_prefill_queries_directed_pairs_then_skips_fresh_snapshots(
        db_session, sessions, capsys):
    add_place(db_session, "a-close", 114.330, 34.800)
    add_place(db_session, "b-near", 114.345, 34.800)
    add_place(db_session, "c-far", 114.600, 34.800)
    db_session.flush()
    calls = []
    now = [PROVIDER_NOW]

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: now[0],
        )
    output = capsys.readouterr().out
    assert code == 0
    assert len(calls) == 8
    taxi_calls = [request for request in calls if request.url.path.endswith("/driving")]
    walk_calls = [request for request in calls if request.url.path.endswith("/walking")]
    assert len(taxi_calls) == 6
    assert {
        (request.url.params["origin"], request.url.params["destination"])
        for request in walk_calls
    } == {
        ("114.330000,34.800000", "114.345000,34.800000"),
        ("114.345000,34.800000", "114.330000,34.800000"),
    }
    assert "地点数=3 有向对数=6 新查taxi=6 新查walk=2 跳过=0 失败=0" in output

    db_session.expire_all()
    rows = db_session.scalars(
        select(ProviderSnapshot).where(ProviderSnapshot.capability == "route")
    ).all()
    assert len(rows) == 8
    for row in rows:
        assert row.trip_id is None
        expected = timedelta(days=30 if row.params["mode"] == "walk" else 7)
        assert row.valid_until - row.fetched_at == expected
        if row.params["mode"] == "taxi":
            assert set(row.data["modes"]) == {"drive", "taxi"}

    before = len(calls)
    capsys.readouterr()
    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: now[0],
        )
    output = capsys.readouterr().out
    assert code == 0
    assert len(calls) == before
    assert "新查taxi=0 新查walk=0 跳过=8 失败=0" in output


def test_default_refresh_window_requeries_only_snapshot_due_within_a_day(
        db_session, sessions, capsys):
    add_place(db_session, "a-close", 114.330, 34.800)
    add_place(db_session, "b-near", 114.345, 34.800)
    add_place(db_session, "c-far", 114.600, 34.800)
    db_session.flush()
    day = PROVIDER_NOW.astimezone(ZoneInfo("Asia/Shanghai")).date()
    locations = prefill_routes.load_locations(sessions)
    _, tasks = prefill_routes.build_route_tasks(locations, day)
    target = next(task for task in tasks if task.mode == "taxi")
    for task in tasks:
        first, second, _ = route_points(task.origin, task.destination)
        params, _, _ = route_parameters(first, second, task.mode, day, time(12, 0), public=True)
        db_session.add(ProviderSnapshot(
            trip_id=None,
            provider="amap",
            capability="route",
            cache_key=task.cache_key,
            params=params,
            status="empty",
            data=None,
            error=None,
            fetched_at=PROVIDER_NOW,
            valid_until=PROVIDER_NOW + timedelta(days=1 if task.cache_key == target.cache_key else 10),
        ))
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    output = capsys.readouterr().out
    assert code == 0
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/driving")
    assert "新查taxi=1 新查walk=0 跳过=7 失败=0" in output


def test_prefill_yields_to_active_planning_job_then_resumes(
        db_session, sessions, capsys):
    add_place(db_session, "a-close", 114.330, 34.800)
    add_place(db_session, "b-near", 114.345, 34.800)
    add_place(db_session, "c-far", 114.600, 34.800)
    db_session.flush()
    job = add_planning_job(
        db_session,
        status="preparing",
        updated_at=PROVIDER_NOW - timedelta(minutes=1),
    )
    job_id = job.job_id
    events = []
    calls = []
    sleeps = []

    def respond(request):
        events.append("request")
        calls.append(request)
        mode = "walk" if request.url.path.endswith("/walking") else "taxi"
        return httpx.Response(200, json=route_payload(mode))

    def fake_sleep(seconds):
        sleeps.append(seconds)
        events.append("sleep")
        with sessions.begin() as session:
            session.get(PlanningJob, job_id).status = "succeeded"

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW, sleep=fake_sleep,
        )
    output = capsys.readouterr().out
    assert code == 0
    assert sleeps == [5]
    assert events[0] == "sleep" and events.count("sleep") == 1
    assert len(calls) == 8 and events[1:].count("request") == 8
    assert "新查taxi=6 新查walk=2 跳过=0 失败=0 实际请求=8 让路等待=5秒" in output


def test_prefill_ignores_planning_job_older_than_ten_minutes(
        db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.35, 34.80)
    db_session.flush()
    add_planning_job(
        db_session,
        status="solving",
        updated_at=PROVIDER_NOW - timedelta(minutes=10),
    )
    calls = []

    def fail_sleep(_seconds):
        raise AssertionError("stale job should not block prefill")

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW, sleep=fail_sleep,
        )
    output = capsys.readouterr().out
    assert code == 0
    assert len(calls) == 2
    assert "让路等待=0秒" in output


def test_dry_run_reports_counts_without_requests_and_ignores_locations_without_usable_coordinates(
        db_session, sessions, capsys):
    add_place(db_session, "a-close", 114.330, 34.800)
    add_place(db_session, "b-near", 114.345, 34.800)
    add_place(db_session, "c-far", 114.600, 34.800)
    add_place(db_session, "d-missing")
    add_place(db_session, "e-unknown-system", 114.700, 34.800, "unknown")
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            ["--dry-run"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    output = capsys.readouterr().out
    assert code == 0
    assert calls == []
    assert len(output.splitlines()) == 1
    assert "地点数=3 有向对数=6 待查taxi=6 待查walk=2 已有可跳过=0" in output


def test_route_tasks_skip_non_catalog_locations():
    first = Location(loc_id="place:a", place_id="a", label="A", lon=114.33, lat=34.80,
                     coordinate_system="gcj02")
    second = Location(loc_id="place:b", place_id="b", label="B", lon=114.34, lat=34.80,
                      coordinate_system="gcj02")
    picked = Location(loc_id="coordinates:picked", place_id=None, label="选点", lon=114.35, lat=34.80,
                      coordinate_system="gcj02")
    pairs, tasks = prefill_routes.build_route_tasks([first, second, picked], DAY)
    assert pairs == 2
    assert {task.mode for task in tasks} == {"taxi", "walk"}
    assert all(task.origin.place_id and task.destination.place_id for task in tasks)


def picked_point(label, lon, lat):
    return Location(loc_id=f"coordinates:gcj02:{lat}:{lon}", place_id=None, label=label, lon=lon, lat=lat,
                    coordinate_system="gcj02")


def test_route_tasks_cover_the_two_stations_but_not_other_picked_points():
    place = Location(loc_id="place:a", place_id="a", label="A", lon=114.35, lat=34.775,
                     coordinate_system="gcj02")
    station_exit = picked_point("开封北站(出站口)", 114.261163, 34.839433)
    pairs, tasks = prefill_routes.build_route_tasks([place, *PUBLIC_STATIONS, station_exit], DAY)
    assert pairs == 6
    assert {(task.origin.label, task.destination.label, task.mode) for task in tasks} == {
        ("A", "开封北站", "taxi"), ("开封北站", "A", "taxi"),
        ("A", "开封站", "taxi"), ("开封站", "A", "taxi"), ("A", "开封站", "walk"), ("开封站", "A", "walk"),
        ("开封北站", "开封站", "taxi"), ("开封站", "开封北站", "taxi"),
    }


def test_prefill_queries_station_legs_then_skips_them_once_fresh(db_session, sessions, capsys, monkeypatch):
    monkeypatch.setattr(prefill_routes, "PUBLIC_STATIONS", PUBLIC_STATIONS)
    add_place(db_session, "near-city-station", 114.350, 34.775)
    db_session.flush()
    calls = []
    for skipped in (0, 8):
        with client_for(calls) as client:
            code = prefill_routes.main(
                [], sessions=sessions, settings=provider_settings(),
                client=client, clock=lambda: PROVIDER_NOW,
            )
        output = capsys.readouterr().out
        assert code == 0
        assert (f"地点数=3 有向对数=6 新查taxi={6 if not skipped else 0} 新查walk={2 if not skipped else 0} "
                f"跳过={skipped} 失败=0") in output
    assert len(calls) == 8
    stations = {"114.261641,34.839203", "114.354785,34.771811"}
    assert {request.url.params["origin"] for request in calls} == stations | {"114.350000,34.775000"}
    assert {request.url.params["destination"] for request in calls} == stations | {"114.350000,34.775000"}
    rows = db_session.scalars(select(ProviderSnapshot).where(ProviderSnapshot.capability == "route")).all()
    assert len(rows) == 8
    assert all(row.trip_id is None and set(row.params) == {"origin", "destination", "mode"} for row in rows)


def test_station_with_a_published_catalog_place_at_its_point_is_not_added_again(
        db_session, sessions, capsys, monkeypatch):
    # The live catalog has both stations as places at exactly the points of the Amap POIs.
    monkeypatch.setattr(prefill_routes, "PUBLIC_STATIONS", PUBLIC_STATIONS)
    add_place(db_session, "kf_north_station", 114.261641, 34.839203)
    add_place(db_session, "kf_station", 114.354785, 34.771811, publish_status="draft")
    add_place(db_session, "near-city-station", 114.350, 34.775)
    db_session.flush()

    assert [location.loc_id for location in prefill_routes.load_locations(sessions)] == [
        "place:kf_north_station", "place:near-city-station", "station:B017A00TFZ"]
    calls = []
    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    assert code == 0
    assert "地点数=3 有向对数=6 新查taxi=6 新查walk=2 跳过=0 失败=0" in capsys.readouterr().out
    assert len(calls) == 8
    assert all(request.url.params["origin"] != request.url.params["destination"] for request in calls)
    stations = {"114.261641,34.839203", "114.354785,34.771811"}
    assert {request.url.params["origin"] for request in calls} == stations | {"114.350000,34.775000"}


def test_missing_amap_key_fails_before_database_or_requests(capsys):
    def unused_sessions():
        raise AssertionError("database should not be opened")

    code = prefill_routes.main(
        [], sessions=unused_sessions, settings=settings("", amap_web_service_key=""),
    )
    assert code != 0
    assert "AMAP_WEB_SERVICE_KEY" in capsys.readouterr().err


def test_daily_quota_stops_immediately_with_nonzero_exit(
        db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.35, 34.80)
    db_session.flush()
    calls = []

    def quota_response(_request):
        return httpx.Response(200, json={"status": "0", "infocode": "10044", "info": "DAILY_QUOTA_EXCEEDED"})

    with client_for(calls, quota_response) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    captured = capsys.readouterr()
    assert code != 0
    assert len(calls) == 1
    assert "10044" in captured.err
    assert "新查taxi=1" in captured.out and "失败=1" in captured.out


def test_max_queries_stops_before_next_request(
        db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.35, 34.80)
    add_place(db_session, "c", 114.40, 34.80)
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            ["--max-queries", "2"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    captured = capsys.readouterr()
    assert code != 0
    assert len(calls) == 2
    assert "--max-queries" in captured.err
    assert "新查taxi=2" in captured.out


def test_twenty_consecutive_non_ok_results_stop_the_run(
        db_session, sessions, capsys):
    for index in range(5):
        add_place(db_session, f"place-{index}", 114.0 + index * 0.1, 34.80)
    db_session.flush()
    calls = []

    def upstream_error(_request):
        return httpx.Response(200, json={"status": "0", "infocode": "10001", "info": "UPSTREAM_ERROR"})

    with client_for(calls, upstream_error) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    captured = capsys.readouterr()
    assert code != 0
    assert len(calls) == 20
    assert "连续 20 次" in captured.err
    assert "失败=20" in captured.out


@pytest.mark.parametrize("status", ["withdrawn", "draft"])
def test_unpublished_places_never_send_coordinates(db_session, sessions, capsys, status):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.35, 34.80)
    add_place(db_session, "hidden", 114.33, 34.81, publish_status=status)
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    assert code == 0
    assert "地点数=2 有向对数=2" in capsys.readouterr().out
    sent = {request.url.params[key] for request in calls for key in ("origin", "destination")}
    assert "114.330000,34.810000" not in sent
    assert sent == {"114.300000,34.800000", "114.350000,34.800000"}


def test_max_queries_counts_rate_limit_retries(db_session, sessions, capsys, monkeypatch):
    monkeypatch.setattr("bianliang.providers.amap.sleep", lambda _seconds: None)
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.35, 34.80)
    db_session.flush()
    calls = []

    with client_for(calls, lambda _request: httpx.Response(429)) as client:
        code = prefill_routes.main(
            ["--max-queries", "1"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    assert code != 0
    assert len(calls) == 1
    assert "--max-queries" in capsys.readouterr().err


def test_never_cached_legs_run_before_refreshing_due_ones(db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    db_session.flush()
    day = PROVIDER_NOW.astimezone(ZoneInfo("Asia/Shanghai")).date()
    _, tasks = prefill_routes.build_route_tasks(prefill_routes.load_locations(sessions), day)
    due = tasks[0]
    first, second, _ = route_points(due.origin, due.destination)
    params, _, _ = route_parameters(first, second, due.mode, day, time(12, 0), public=True)
    db_session.add(ProviderSnapshot(
        trip_id=None, provider="amap", capability="route", cache_key=due.cache_key,
        params=params, status="empty", data=None, error=None,
        fetched_at=PROVIDER_NOW, valid_until=PROVIDER_NOW + timedelta(days=1),
    ))
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            ["--max-queries", "1"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    capsys.readouterr()
    assert code != 0
    assert len(calls) == 1
    assert (calls[0].url.params["origin"], calls[0].url.params["destination"]) == (
        "114.400000,34.800000", "114.300000,34.800000")


@pytest.mark.parametrize("change", ["withdrawn", "moved", "cached_by_planner"])
def test_leg_that_changed_while_yielding_is_skipped(db_session, sessions, capsys, change):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    db_session.flush()
    job_id = add_planning_job(
        db_session, status="solving", updated_at=PROVIDER_NOW - timedelta(minutes=1),
    ).job_id
    day = PROVIDER_NOW.astimezone(ZoneInfo("Asia/Shanghai")).date()
    _, tasks = prefill_routes.build_route_tasks(prefill_routes.load_locations(sessions), day)
    calls = []

    def fake_sleep(_seconds):
        with sessions.begin() as session:
            session.get(PlanningJob, job_id).status = "succeeded"
            if change == "withdrawn":
                session.get(content.Place, "b").publish_status = "withdrawn"
            elif change == "moved":
                session.get(content.Place, "b").longitude = 114.41
            else:
                for task in tasks:
                    first, second, _ = route_points(task.origin, task.destination)
                    params, _, _ = route_parameters(first, second, task.mode, day, time(12, 0), public=True)
                    session.add(ProviderSnapshot(
                        trip_id=None, provider="amap", capability="route", cache_key=task.cache_key,
                        params=params, status="empty", data=None, error=None,
                        fetched_at=PROVIDER_NOW, valid_until=PROVIDER_NOW + timedelta(days=7),
                    ))

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW, sleep=fake_sleep,
        )
    assert code == 0
    assert calls == []
    assert "新查taxi=0 新查walk=0 跳过=2 失败=0" in capsys.readouterr().out


def test_daily_budget_leaves_quota_for_visitors(db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    add_place(db_session, "c", 114.50, 34.80)
    for index in range(3):
        db_session.add(ProviderSnapshot(
            trip_id=None, provider="amap", capability="route", cache_key=f"visitor-{index}",
            params={}, status="empty", data=None, error=None,
            fetched_at=PROVIDER_NOW - timedelta(hours=1), valid_until=PROVIDER_NOW + timedelta(days=1),
        ))
    db_session.flush()
    calls = []

    with client_for(calls) as client:
        code = prefill_routes.main(
            ["--daily-budget", "5"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    captured = capsys.readouterr()
    assert code == 0
    assert len(calls) == 2
    assert "今天高德已查 5 次" in captured.out


def test_run_pauses_at_stop_time_without_sending(db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    db_session.flush()
    calls = []
    late = PROVIDER_NOW.replace(hour=9, minute=30)  # 17:30 in Shanghai

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: late,
        )
    captured = capsys.readouterr()
    assert code == 0
    assert calls == []
    assert "已到 17:00" in captured.out


def test_all_queries_failing_exits_nonzero(db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    db_session.flush()
    calls = []

    with client_for(calls, lambda _request: httpx.Response(503)) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW,
        )
    captured = capsys.readouterr()
    assert code != 0
    assert len(calls) == 2
    assert "实际发出 2 次请求，没有一次成功" in captured.err


def add_visitor_queries(session, count, at=PROVIDER_NOW):
    for index in range(count):
        session.add(ProviderSnapshot(
            trip_id=None, provider="amap", capability="route", cache_key=f"visitor-{at}-{index}",
            params={}, status="empty", data=None, error=None,
            fetched_at=at, valid_until=at + timedelta(days=1),
        ))


def test_queries_made_by_planners_while_yielding_count_against_budget(
        db_session, sessions, capsys, monkeypatch):
    monkeypatch.setattr(prefill_routes, "PLANNER_CHECK_INTERVAL_SECONDS", 0)
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    add_place(db_session, "c", 114.50, 34.80)
    db_session.flush()
    calls = []
    jobs = []

    def respond(request):
        calls.append(request)
        if len(calls) == 1:
            # A visitor starts planning right after the first prefill query.
            with sessions.begin() as session:
                jobs.append(add_planning_job(
                    session, status="preparing", updated_at=PROVIDER_NOW - timedelta(minutes=1)).job_id)
        return httpx.Response(200, json=route_payload("taxi"))

    def fake_sleep(_seconds):
        with sessions.begin() as session:
            add_visitor_queries(session, 10)
            session.get(PlanningJob, jobs[0]).status = "succeeded"

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        code = prefill_routes.main(
            ["--daily-budget", "8"], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: PROVIDER_NOW, sleep=fake_sleep,
        )
    captured = capsys.readouterr()
    assert code == 0
    assert len(calls) == 1
    assert "今天高德已查 11 次" in captured.out


def test_deadline_reached_while_yielding_stops_without_sending(db_session, sessions, capsys):
    add_place(db_session, "a", 114.30, 34.80)
    add_place(db_session, "b", 114.40, 34.80)
    db_session.flush()
    now = [PROVIDER_NOW.replace(hour=8, minute=59)]  # 16:59 in Shanghai
    job_id = add_planning_job(
        db_session, status="solving", updated_at=now[0] - timedelta(minutes=1)).job_id
    calls = []

    def fake_sleep(_seconds):
        now[0] = PROVIDER_NOW.replace(hour=9, minute=1)
        with sessions.begin() as session:
            session.get(PlanningJob, job_id).updated_at = now[0]

    with client_for(calls) as client:
        code = prefill_routes.main(
            [], sessions=sessions, settings=provider_settings(),
            client=client, clock=lambda: now[0], sleep=fake_sleep,
        )
    assert code == 0
    assert calls == []
    assert "已到 17:00" in capsys.readouterr().out
