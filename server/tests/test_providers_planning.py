from datetime import time
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from bianliang.content.models import Place
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.worker import Worker
from bianliang.planner.contract import Location
from bianliang.planner.policy import POLICY
from bianliang.planning.handler import make_handler
from bianliang.planning.models import CandidatePlan
from bianliang.planning.transfers import Estimate, FixtureTransferProvider, Gap
from bianliang.planning.weather_rules import apply_weather, prefer_taxi
from bianliang.providers.amap import AmapTransferProvider
from bianliang.providers.models import ProviderSnapshot
from tests.planning_helpers import DAY, document, enqueue, lunch, prepared
from tests.provider_helpers import SECRET, route_payload, success_response
from tests.test_providers import providers  # noqa: F401


def locate_catalog(session):
    for index, place in enumerate(session.scalars(select(Place).order_by(Place.place_id))):
        place.longitude, place.latitude, place.coordinate_system = 114.33+index*.002, 34.80, "gcj02"
    session.flush()


def test_transfer_queries_each_mode_once_shares_drive_and_selects_fastest(providers):
    service = providers()
    provider = AmapTransferProvider(service.amap, departure_time=time(9))
    start = Location(loc_id="a", place_id=None, label="A", lon=114.33, lat=34.8, coordinate_system="gcj02")
    end = Location(loc_id="b", place_id=None, label="B", lon=114.35, lat=34.8, coordinate_system="gcj02")
    result = provider.estimate(start, end, ["walk", "transit", "drive", "taxi"], DAY)
    assert result.mode == "drive" and result.minutes == 5
    assert len(providers.calls) == 3 and set(result.source_ref["modes"]) == {"walk", "transit", "drive", "taxi"}
    assert result.source_ref["modes"]["taxi"]["cost"] == {"amount_minor": 1550, "unit": "vehicle", "known": True}
    assert result.source_ref["modes"]["taxi"]["source_ref"] == result.source_ref["modes"]["drive"]["source_ref"]
    assert "taxi_wait_min" not in result.source_ref


@pytest.mark.parametrize("walk_m,walk_min,taxi_min,modes,sunny,rainy", [
    (342, 5, 6, ["walk", "taxi"], ("walk", 5), ("walk", 5)),
    (540, 8, 5, ["walk", "taxi"], ("walk", 8), ("taxi", 10)),
    (667, 9, 7, ["walk", "taxi"], ("walk", 9), ("taxi", 12)),
    (1191, 16, 10, ["walk", "taxi"], ("taxi", 15), ("taxi", 15)),
    (1406, 19, 9, ["walk", "taxi"], ("taxi", 14), ("taxi", 14)),
    (400, 10, 5, ["walk", "taxi"], ("walk", 10), ("walk", 10)),
    (400, 10, 5, ["taxi", "walk"], ("walk", 10), ("walk", 10)),
])
def test_amap_transfer_applies_taxi_wait_before_mode_selection_and_weather(providers, walk_m, walk_min, taxi_min,
                                                                          modes, sunny, rainy):
    def upstream(request):
        walking = request.url.path.endswith("/walking")
        payload = route_payload("walk" if walking else "taxi")
        path = payload["route"]["paths"][0]
        path["cost"]["duration"] = str((walk_min if walking else taxi_min) * 60)
        if walking:
            path["distance"] = str(walk_m)
        return httpx.Response(200, json=payload)

    service = providers(upstream)
    provider = AmapTransferProvider(service.amap, departure_time=time(9))
    start = Location(loc_id="a", place_id=None, label="A", lon=114.33, lat=34.8, coordinate_system="gcj02")
    end = Location(loc_id="b", place_id=None, label="B", lon=114.35, lat=34.8, coordinate_system="gcj02")
    result = provider.estimate(start, end, modes, DAY)
    assert isinstance(result, Estimate) and (result.mode, result.minutes) == sunny
    assert result.source_ref.get("taxi_wait_min") == (5 if sunny[0] == "taxi" else None)

    leg = {"mode": result.mode, "minutes": result.minutes, "source_ref": result.source_ref,
           "walking_m": walk_m if result.mode == "walk" else 0}
    assert prefer_taxi(leg) is (sunny[0] != rainy[0])
    assert (leg["mode"], leg["minutes"]) == rainy
    reference = leg["source_ref"]
    assert reference.get("taxi_wait_min") == (5 if rainy[0] == "taxi" else None)
    assert reference["modes"]["taxi"]["minutes"] == taxi_min
    assert reference["snapshot_id"] == reference["modes"][rainy[0]]["source_ref"]
    assert len(providers.calls) == 2


@pytest.mark.parametrize("modes,route_minutes,expected,forecast,expected_after_weather", [
    (["taxi", "walk"], {"walk": 9, "taxi": 4}, ("walk", 9), "晴", ("walk", 9)),
    (["walk", "taxi"], {"walk": 9, "taxi": 4}, ("walk", 9), "晴", ("walk", 9)),
    (["walk", "taxi"], {"walk": 10, "taxi": 4}, ("taxi", 9), "晴", ("taxi", 9)),
    (["taxi", "transit"], {"transit": 12, "taxi": 7}, ("taxi", 12), "晴", ("taxi", 12)),
    (["transit", "taxi"], {"transit": 12, "taxi": 7}, ("transit", 12), "晴", ("transit", 12)),
    (["taxi", "walk"], {"walk": 9, "taxi": 4}, ("walk", 9), "小雨", ("taxi", 9)),
])
def test_transfer_mode_tiebreak(modes, route_minutes, expected, forecast, expected_after_weather):
    def route(origin, destination, mode, day, departure, *, before_send, before_retry, public):
        return SimpleNamespace(status="ok", snapshot_id=f"{mode}-snapshot",
                               data={"modes": {mode: {"minutes": route_minutes[mode], "distance_m": 500}}})

    provider = AmapTransferProvider(SimpleNamespace(route=route), departure_time=time(9))
    start = Location(loc_id="a", place_id=None, label="A", lon=114.33, lat=34.8, coordinate_system="gcj02")
    end = Location(loc_id="b", place_id=None, label="B", lon=114.335, lat=34.8, coordinate_system="gcj02")
    result = provider.estimate(start, end, modes, DAY)
    assert isinstance(result, Estimate)
    assert (result.mode, result.minutes) == expected
    note = "交通耗时为参考估计；道路拥堵不等于景区排队。"
    if "transit" in modes:
        note += "公交耗时按常规时段估算，发车以现场为准。"
    assert result.source_ref["note"] == note
    assert result.source_ref["snapshot_id"] == f"{result.mode}-snapshot"

    leg = {"date": str(DAY), "mode": result.mode, "minutes": result.minutes, "source_ref": result.source_ref,
           "walking_m": 500 if result.mode == "walk" else 0}
    apply_weather({"document": document(transport_modes=modes), "transfers": [leg], "assumptions": [],
                   "weather": [{"date": str(DAY), "status": "ok", "data": {"text_day": forecast}}]})
    assert (leg["mode"], leg["minutes"]) == expected_after_weather
    assert leg["source_ref"]["snapshot_id"] == f"{leg['mode']}-snapshot"


@pytest.mark.parametrize("system", ["unknown", "nonstandard_legacy_tag", "gcj02", "wgs84", "GCJ02", " WGS84 "])
def test_transfer_coordinate_conversion_or_gap_never_uses_unknown_coordinates(providers, system):
    service = providers()
    provider = AmapTransferProvider(service.amap, departure_time=time(9))
    start = Location(loc_id="a", place_id=None, label="A", lon=116.404, lat=39.915, coordinate_system=system)
    end = Location(loc_id="b", place_id=None, label="B", lon=116.42, lat=39.92, coordinate_system="gcj02")
    result = provider.estimate(start, end, ["walk"], DAY)
    normalized = system.strip().lower()
    if normalized not in ("gcj02", "wgs84"):
        assert isinstance(result, Gap) and result.reason == "coordinate_unavailable" and not providers.calls
    else:
        expected = "116.410244,39.916404" if normalized == "wgs84" else "116.404000,39.915000"
        assert providers.calls[0].url.params["origin"] == expected


def test_transfer_checks_worker_before_each_mode_and_stops_queries(providers):
    from bianliang.jobs.errors import JobInterrupted

    progress = []
    def before_query():
        progress.append(True)
        if len(progress) == 2:
            raise JobInterrupted()
    service = providers()
    provider = AmapTransferProvider(service.amap, departure_time=time(9), before_query=before_query)
    start = Location(loc_id="a", place_id=None, label="A", lon=114.33, lat=34.8, coordinate_system="gcj02")
    end = Location(loc_id="b", place_id=None, label="B", lon=114.35, lat=34.8, coordinate_system="gcj02")
    with pytest.raises(JobInterrupted):
        provider.estimate(start, end, ["walk", "transit", "taxi"], DAY)
    assert len(providers.calls) == 1 and len(progress) == 2


@pytest.mark.parametrize(("failure", "expected_calls", "expected_status"), [
    ("recover", 3, "ok"), ("rate", 3, "rate_limited"), ("timeout", 1, "timeout"),
    ("invalid", 1, "invalid_response"),
])
def test_amap_transfer_retries_only_rate_limits(db_session, providers, monkeypatch, failure, expected_calls, expected_status):
    delays, permits = [], []
    monkeypatch.setattr("bianliang.providers.amap.sleep", delays.append)
    monkeypatch.setattr("bianliang.providers.amap.uniform", lambda *args: 0)

    def upstream(request):
        assert len(permits) == len(providers.calls)
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if failure == "invalid":
            return httpx.Response(200, text="invalid")
        if failure == "recover" and len(providers.calls) == 3:
            return success_response(request)
        return httpx.Response(200, json={"status": "0", "infocode": "10021"})

    service = providers(upstream)
    service.amap.limiter = SimpleNamespace(acquire=lambda: permits.append(True))
    provider = AmapTransferProvider(service.amap, departure_time=time(9))
    start = Location(loc_id="a", place_id=None, label="A", lon=114.33, lat=34.8, coordinate_system="gcj02")
    end = Location(loc_id="b", place_id=None, label="B", lon=114.35, lat=34.8, coordinate_system="gcj02")
    result = provider.estimate(start, end, ["taxi"], DAY)
    assert len(providers.calls) == expected_calls
    assert delays == ([0.5, 1.2] if expected_calls == 3 else [])
    if expected_status == "ok":
        assert isinstance(result, Estimate) and (result.mode, result.minutes) == ("taxi", 10)
        assert result.source_ref["taxi_wait_min"] == 5 and not result.source_ref["failures"]
        snapshot = db_session.get(ProviderSnapshot, UUID(result.source_ref["snapshot_id"]))
        assert snapshot.data["modes"]["taxi"]["minutes"] == result.source_ref["modes"]["taxi"]["minutes"] == 5
        assert provider.estimate(start, end, ["taxi"], DAY) == result
        assert len(providers.calls) == expected_calls
    else:
        assert isinstance(result, Gap) and result.reason == "provider_unavailable"
        assert result.source_ref["failures"][0]["status"] == expected_status
        assert isinstance(provider.estimate(start, end, ["taxi"], DAY), Gap)
        assert len(providers.calls) == expected_calls * 2


def test_cancel_running_job_during_amap_backoff(planning_sessions, db_session, providers, monkeypatch):
    from bianliang.jobs.service import cancel_job
    from bianliang.planning import handler
    from tests.test_workspace import OWNER

    locate_catalog(db_session)
    service = providers(lambda request: httpx.Response(429))
    monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", SECRET)
    monkeypatch.setattr(handler, "ProviderService", lambda *args, **kwargs: service)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(transport_modes=["taxi"]))
    delays = []

    def cancel_during_sleep(delay):
        delays.append(delay)
        with planning_sessions.begin() as session:
            assert cancel_job(session, job.job_id, OWNER["X-BL-Owner"])[1] == 202

    monkeypatch.setattr("bianliang.providers.amap.sleep", cancel_during_sleep)
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler())
    assert Worker(planning_sessions, handlers=handlers).run_once(job_id=job.job_id)
    with planning_sessions() as session:
        assert session.get(PlanningJob, job.job_id).status == "cancelled"
    assert len(providers.calls) == 1 and delays == [0.1]


@pytest.mark.parametrize("success", [True, False])
def test_default_s5_handler_uses_amap_snapshots_or_transfer_gaps(planning_sessions, db_session, providers, monkeypatch, success):
    from bianliang.planning import handler

    locate_catalog(db_session)
    service = providers() if success else providers(lambda request: httpx.Response(503))
    monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", SECRET)
    monkeypatch.setattr(handler, "ProviderService", lambda *args, **kwargs: service)
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(transport_modes=["walk", "transit", "drive", "taxi"]))
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler())
    assert Worker(planning_sessions, handlers=handlers).run_once()
    with planning_sessions() as session:
        saved = session.get(PlanningJob, job.job_id)
        facts = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        assert saved.status == "succeeded"
        if success:
            assert saved.business_result == "feasible"
            expected_modes = {
                ("place:start", "place:end"): {"walk", "transit", "drive", "taxi"},
                ("place:start", "place:park"): {"walk", "drive", "taxi"},
                ("place:park", "place:end"): {"walk", "drive", "taxi"},
            }
            assert len(facts["transfers"]) == len(expected_modes)
            for transfer in facts["transfers"]:
                reference = transfer["source_ref"]
                pair = (transfer["from_loc"], transfer["to_loc"])
                assert transfer["minutes"] == 5 and set(reference["modes"]) == expected_modes[pair]
                assert session.get(ProviderSnapshot, UUID(reference["snapshot_id"])) is not None
                assert all(session.get(ProviderSnapshot, UUID(estimate["source_ref"])) is not None for estimate in reference["modes"].values())
            assert sum(request.url.path.startswith("/v5/direction/") for request in providers.calls) == 7
            assert session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)).status == "confirmable"
        else:
            assert saved.business_result == "need_facts" and not facts["transfers"]
            gaps = [gap for gap in facts["gaps"] if gap["field"] == "transfer"]
            assert gaps and all(gap["reason"] == "provider_unavailable" and gap["source_ref"]["failures"] for gap in gaps)
            assert all(gap["requirement"] == "blocking" for gap in gaps)


def test_default_s5_without_key_keeps_unavailable_provider(planning_sessions, providers):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(day_windows={"state": "unset", "value": None}))
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler())
    assert Worker(planning_sessions, handlers=handlers).run_once()
    with planning_sessions() as session:
        assert session.get(PlanningJob, job.job_id).business_result == "need_facts"
    assert not providers.calls


def test_thirty_meal_vendors_pruned_before_transfer_queries(db_session, planning_catalog):
    locate_catalog(db_session)
    vendors = []
    for index in range(28):
        identity = f"additional{index:02}"
        place = planning_catalog.place(identity, "restaurant", catalog=False)
        place.longitude, place.latitude, place.coordinate_system = 115+index*.001, 34.8, "gcj02"
        planning_catalog.opening(identity)
        planning_catalog.vendor(identity, identity)
        vendors.append(identity)
    planning_catalog.food("food_wb_000003", vendors)
    provider = FixtureTransferProvider(default_minutes=5)
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()), provider)
    meals = [a for a in snapshot["activities"] if a["kind"] == "meal"]
    assert len(meals) == POLICY.meal_min_vendors == 6
    vendors = {snapshot["activity_details"][a["activity_id"]]["vendor_id"] for a in meals}
    assert vendors == {"vendor1", "vendor2", "additional00", "additional01", "additional02", "additional03"}
    meal_locations = {activity["loc_id"] for activity in meals}
    assert not any({origin, destination} <= meal_locations for origin, destination, *_ in provider.calls)
    assert len(provider.calls) == 27
    assert all(origin != "place:end" and destination != "place:start" for origin, destination, *_ in provider.calls)
    assumption = next(row for row in snapshot["assumptions"] if row["code"] == "meal_candidates_pruned")
    assert (assumption["kept"], assumption["available"], assumption["nearby_limit"]) == (6, 30, 3)
    assert snapshot["planner_input"]["policy_version"] == "s19-v2"
    assert all(row["minutes"] == 5 and row["source_ref"]["kind"] == "fixture" for row in snapshot["transfers"])


def test_meal_pruning_unknown_coordinates_last_and_vendor_id_breaks_ties(db_session, planning_catalog):
    vendors = ("a_unknown", "a_known", "b_known", "c_known", "d_known", "e_known")
    for identity in vendors:
        place = planning_catalog.place(identity, "restaurant", catalog=False)
        if identity != "a_unknown":
            place.longitude, place.latitude, place.coordinate_system = 114.34, 34.80, "gcj02"
        planning_catalog.opening(identity)
        planning_catalog.vendor(identity, identity)
    planning_catalog.food("food_wb_000003", vendors)
    # Endpoints and selected park have no coordinates; known vendor coordinates still precede unknown ones.
    snapshot = prepared(db_session, [("place:park", "must")], document(meal_authorizations=lunch()))
    vendors = {snapshot["activity_details"][a["activity_id"]]["vendor_id"] for a in snapshot["activities"] if a["kind"] == "meal"}
    assert vendors == {"vendor1", "vendor2", "a_known", "b_known", "c_known", "d_known"}
    assumption = next(row for row in snapshot["assumptions"] if row["code"] == "meal_candidates_pruned")
    assert (assumption["kept"], assumption["available"]) == (6, 8)


def test_nested_sessions_and_endpoint_backwards_pairs_are_never_queried(db_session, planning_catalog):
    provider = FixtureTransferProvider(default_minutes=5)
    selections = [("place:park", "must"), ("program:show1", "want"), ("program:show2", "want"),
                  ("place:start", "must"), ("place:end", "must")]
    doc = document(visit_durations={"place:park": {"minutes": 180}, "place:start": {"minutes": 10}, "place:end": {"minutes": 10}})
    prepared(db_session, selections, doc, provider)
    assert {(origin, destination) for origin, destination, *_ in provider.calls} == {
        ("place:start", "place:park"), ("place:start", "place:end"), ("place:park", "place:end")}


def test_repeated_session_gaps_are_deduplicated(db_session, planning_catalog):
    planning_catalog.show_session("show1", "13:00", "13:30")
    planning_catalog.show_session("show1", "15:00", "15:30")
    selections = [("program:show1", "must")]
    snapshot = prepared(db_session, selections, document(visit_durations={}))
    keys = [tuple(gap.get(name) for name in ("field", "reason", "object_type", "object_id", "item_id")) for gap in snapshot["gaps"]]
    assert len(keys) == len(set(keys))
    repeated = [gap for gap in snapshot["gaps"] if gap["reason"] == "necessary_entry_not_authorized"]
    assert len(repeated) == 1
