from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from bianliang.assistant.client import ScriptedModelClient
from bianliang.content.models import Place
from bianliang.expenses.service import budget_summary
from bianliang.itinerary.confirmation import confirm
from bianliang.itinerary.schemas import ConfirmItinerary
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.lodging import LODGING_MESSAGES, recommend, search_missing
from bianliang.planning.models import CandidatePlan
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.providers.flyai import FlyAIProvider
from bianliang.providers.models import ProviderSnapshot
from bianliang.providers.schemas import Outcome, Source, failure
from bianliang.providers.snapshots import SnapshotStore
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_models import OvernightChoice
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.models import Trip
from tests.itinerary_helpers import frozen_body
from tests.planning_helpers import DAY, at, document, enqueue
from tests.provider_helpers import fake_cli, settings
from tests.s3_helpers import change, patch
from tests.test_multiday import trip_document
from tests.test_workspace import OWNER


def hotel(identity, price, *, lon=114.35, rating=4, stars=3, basis="room_night", crs="gcj02"):
    return {"hotel_id": identity, "name": identity, "address": "测试地址", "price_minor": price,
            "price_basis": basis, "location": {"lon": lon, "lat": 34.8, "coordinate_system": crs},
            "rating": rating, "stars": stars, "booking_url": "https://hotel.fliggy.com/test"}


class Hotels:
    def __init__(self, sessions, outcome):
        self.store = SnapshotStore(sessions)
        self.outcome = outcome
        self.calls = []

    def flyai_hotel_search(self, check_in, check_out, adults):
        self.calls.append((check_in, check_out, adults))
        return self.store.query("flyai", "hotel_search", {"check_in": str(check_in), "check_out": str(check_out), "adults": adults},
                                Source(name="synthetic", endpoint_path="fixture"), timedelta(0), lambda: self.outcome)


def budget(price, *, per="group", categories=("lodging",), mode="total"):
    return {"state": "value", "strength": "soft", "value": {"amount_minor": price, "currency": "CNY", "per": per,
            "period": "trip", "categories": list(categories), "mode": mode, "baseline_expense_revision": 0}}


def setup_job(sessions, doc=None, *, selections=(("place:park", "must"),)):
    with sessions.begin() as session:
        for identity in ("start", "end", "park"):
            row = session.get(Place, identity)
            row.longitude, row.latitude, row.coordinate_system = 114.35, 34.8, "gcj02"
        return enqueue(session, selections, doc or trip_document())


def run_job(sessions, hotels, job_id, *, model_client=None, provider=None):
    from bianliang.jobs.handlers import HandlerRegistry
    from bianliang.jobs.worker import Worker
    from bianliang.planning.handler import make_handler
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=provider or FixtureTransferProvider(default_minutes=5), hotels=hotels,
                                           model_client=model_client))
    assert Worker(sessions, handlers=handlers).run_once(job_id=job_id)
    with sessions() as session:
        return session.get(PlanningJob, job_id), session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job_id))


def test_recommends_median_of_nearby_prices_and_confirms_in_same_transaction(planning_sessions):
    job = setup_job(planning_sessions)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("nearest", 10000), hotel("mid", 20000, lon=114.351),
        hotel("third", 30000, lon=114.352), hotel("far", 15000, lon=114.38), hotel("outside", 5000, lon=115.4)]}))
    result, candidate = run_job(planning_sessions, hotels, job.job_id)
    assert result.business_result == "feasible", (result.business_result, result.error)
    assert candidate.status == "confirmable"
    assert hotels.calls == [(DAY, DAY + timedelta(days=1), 2)]
    stay = candidate.days[0]["overnight"]
    assert stay["hotel_id"] == "mid"
    assert stay["selection"] == "system_recommended" and stay["booking"] == "not_booked"
    assert stay["booking_url"] and stay["quoted_at"] and stay["place"]["address"]
    assert [row["hotel_id"] for row in stay["alternatives"]] == ["nearest", "third", "far"]
    assert candidate.days[0]["end"] == candidate.days[1]["start"]
    assert candidate.days[0]["end"]["label"] == "mid"
    assert not result.result_ref["needs"]
    request = ConfirmItinerary(candidate_id=candidate.candidate_id, idempotency_key="recommendation-confirm",
                               expected_base_itinerary_version_id=None, expected_progress_version=0)
    with planning_sessions() as session:
        assert session.scalar(select(OvernightChoice).where(OvernightChoice.trip_id == job.trip_id)) is None
        assert session.get(ProviderSnapshot, UUID(stay["provider_snapshot_id"])).params["check_in"] == str(DAY)
        receipt, created = confirm(session, job.trip_id, OWNER["X-BL-Owner"], request)
        again, repeated = confirm(session, job.trip_id, OWNER["X-BL-Owner"], request)
        assert created and not repeated and receipt.receipt.receipt_id == again.receipt.receipt_id
        chosen = session.scalar(select(OvernightChoice).where(OvernightChoice.trip_id == job.trip_id))
        assert chosen.kind == "hotel_candidate" and not chosen.booked and chosen.revision == 1
        assert chosen.provenance["source"] == "plan_confirmation"
        assert receipt.itinerary_version.content["days"][0]["overnight"]["selection"] == "selected"
        summary = budget_summary(session, session.get(Trip, job.trip_id), candidate.candidate_id)
        assert summary.estimated_pending.known_total_minor == 20000


def test_two_days_recommend_lodging_and_freeze_visit_estimates(planning_catalog, planning_sessions):
    second_day = DAY + timedelta(days=1)
    second_stop = planning_catalog.place("second-stop")
    second_stop.suggested_stay_range = {"min_minutes": 60, "max_minutes": 120}
    planning_catalog.opening("second-stop", day=second_day)
    doc = trip_document(visit_durations={"state": "unset", "value": None})
    job = setup_job(planning_sessions, doc, selections=[("place:park", "must"), ("place:second-stop", "must")])
    hotels = Hotels(planning_sessions, Outcome("ok", {"price_basis": "display_only", "hotels": [
        hotel("first", 12000, basis="display_only"), hotel("middle", 15000, basis="display_only"),
        hotel("last", 18000, basis="display_only"),
    ]}))
    explanation = "按景区活动规模估计。"
    model = ScriptedModelClient([{"park": {"minutes": 110, "explanation": explanation}}])

    result, candidate = run_job(planning_sessions, hotels, job.job_id, model_client=model)

    assert result.business_result == "feasible", (result.business_result, result.error)
    assert candidate.status == "confirmable"
    assert not result.result_ref["needs"]
    assert not any(gap["field"] == "visit_durations" for gap in result.result_ref["gaps"])
    assert hotels.calls == [(DAY, second_day, 2)] and len(model.calls) == 1
    first, second = candidate.days
    assert first["end"] == second["start"]
    stay = first["overnight"]
    assert stay["hotel_id"] == "middle" and stay["selection"] == "system_recommended"
    assert stay["booking"] == "not_booked" and stay["quote"]["price_basis"] == "display_reference"
    assert stay["place"]["coordinate_system"] == "gcj02"
    assert [(activity["item_id"], activity["duration_min"], activity["visit_duration"]["basis"])
            for day in candidate.days for activity in day["activities"]] == [
        ("place:park", 110, "model_estimate"), ("place:second-stop", 90, "data"),
    ]
    assert first["activities"][0]["visit_duration"]["explanation"] == explanation
    request = ConfirmItinerary(candidate_id=candidate.candidate_id, idempotency_key="hotel-and-duration-confirm",
                               expected_base_itinerary_version_id=None, expected_progress_version=0)
    with planning_sessions() as session:
        receipt, created = confirm(session, job.trip_id, OWNER["X-BL-Owner"], request)
        saved_first, saved_second = receipt.itinerary_version.content["days"]
        assert created and saved_first["overnight"]["booking"] == "not_booked"
        assert saved_first["activities"][0]["visit_duration"] == first["activities"][0]["visit_duration"]
        assert saved_second["activities"][0]["visit_duration"] == second["activities"][0]["visit_duration"]


def test_two_days_distribute_four_must_interests_across_recommended_hotel(planning_catalog, planning_sessions):
    first, second = date(2026, 11, 21), date(2026, 11, 22)
    for identity, name, kind, opens, minutes in [
        ("garden", "清明上河园", "theme_park", "09:00", 240),
        ("prefecture", "开封府", "scenic", "09:00", 140),
        ("first-restaurant", "第一楼", "restaurant", "12:00", None),
        ("huang-restaurant", "黄家老店（宋城路店）", "restaurant", "13:00", None),
    ]:
        place = planning_catalog.place(identity, kind, catalog=kind != "restaurant")
        place.name, place.suggested_stay_min = name, minutes
        for day in (first, second):
            planning_catalog.opening(identity, opens, "20:00", day=day)
    planning_catalog.vendor("first", "first-restaurant")
    planning_catalog.vendor("huang", "huang-restaurant")
    planning_catalog.session.commit()
    station = {"place_id": "start", "label": "开封北站", "coordinate_system": "unknown"}
    doc = document(dates={"start_date": str(first), "end_date": str(second)},
                   day_windows={"default": {"start": "09:00", "end": "20:00"}, "overrides": {}},
                   start_point=station, end_point=station, visit_durations={})
    items = ["place:garden", "place:prefecture", "vendor:first", "vendor:huang"]
    job = setup_job(planning_sessions, doc, selections=[(item, "must") for item in items])
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("fixture-hotel", 11900)]}))
    stay = "coordinates:gcj02:34.8:114.35"
    provider = FixtureTransferProvider({
        (origin, target): Estimate(minutes, "walk", {"kind": "fixture"})
        for origin, target, minutes in [
            ("place:start", "place:prefecture", 36), ("place:prefecture", "place:first-restaurant", 18),
            ("place:first-restaurant", "place:huang-restaurant", 19), ("place:huang-restaurant", "place:garden", 21),
            ("place:garden", stay, 5), (stay, "place:start", 5),
        ]
    }, default_minutes=45)

    result, saved = run_job(planning_sessions, hotels, job.job_id, provider=provider)

    assert result.business_result == "feasible" and saved.status == "confirmable"
    assert hotels.calls == [(first, second, 2)]
    outward, returning = saved.days
    assert outward["start"]["place_id"] == returning["end"]["place_id"] == "start"
    assert outward["end"] == returning["start"]
    assert outward["overnight"]["selection"] == "system_recommended"
    scheduled = [[item for row in day["activities"] for item in row["satisfies_items"]] for day in saved.days]
    assert sorted(scheduled[0] + scheduled[1]) == sorted(items)
    assert all(scheduled), scheduled

    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot["planner_input"]
    original = solve(PlannerInput.model_validate({**frozen, "policy_version": "s18-v1"}))
    assert original.stop_reason == "optimal"
    assert [(row.date, row.start) for row in original.schedule] == [(first, 576), (first, 734), (first, 798), (first, 864)]


def test_flyai_display_price_with_unlabelled_coordinates_is_costed_as_an_estimate(planning_sessions):
    job = setup_job(planning_sessions, trip_document(budget=budget(17000)))
    display_hotel = {"hotel_id": "flyai:76046703", "name": "如家华驿精选酒店(开封清明上河园鼓楼夜市店)",
                     "address": "省府西街33号", "price_minor": 15400, "price_display": "¥154",
                     "location": {"lat": 34.794937, "lon": 114.344236, "coordinate_system": "unknown"},
                     "booking_url": "https://router.feizhu.com/test"}
    options = {"price_basis": "display_only", "hotels": [display_hotel, hotel("missing", None)]}
    result, candidate = run_job(planning_sessions, Hotels(planning_sessions, Outcome("ok", options)), job.job_id)
    assert result.business_result == "feasible" and candidate.status == "confirmable"
    stay = candidate.days[0]["overnight"]
    quote = {"amount_minor": 15400, "unit": "room_night", "known": True, "price_basis": "display_reference"}
    assert stay["hotel_id"] == "flyai:76046703" and stay["quote"] == quote and not stay["alternatives"]
    assert stay["place"]["coordinate_system"] == "gcj02"
    assert candidate.days[0]["end"] == candidate.days[1]["start"]
    request = ConfirmItinerary(candidate_id=candidate.candidate_id, idempotency_key="reference-price-confirm",
                               expected_base_itinerary_version_id=None, expected_progress_version=0)
    with planning_sessions() as session:
        summary = budget_summary(session, session.get(Trip, job.trip_id), candidate.candidate_id)
        assert summary.estimated_pending.known_total_minor == 15400
        assert summary.estimated_pending.unknown_count == 0 and summary.can_claim_within_hard_budget
        assert summary.estimated_pending.items[0]["price_basis"] == "display_reference"
        assert "住宿估计费用含飞猪展示参考价，以预订页为准。" in summary.notes
        receipt, _ = confirm(session, job.trip_id, OWNER["X-BL-Owner"], request)
        chosen = session.scalar(select(OvernightChoice).where(OvernightChoice.trip_id == job.trip_id))
        assert chosen.quote == quote and not chosen.booked
        assert chosen.provenance["coordinate_basis"] == stay["coordinate_basis"]
        assert receipt.itinerary_version.content["days"][0]["overnight"]["quote"] == quote


@pytest.mark.parametrize("outcome,reason,message", [
    (failure("not_configured", "not_configured"), "hotel_not_configured", "暂时查不到合适的酒店，请自己选择或填写已订酒店"),
    (failure("timeout", "timeout"), "hotel_query_failed", "暂时查不到合适的酒店，请自己选择或填写已订酒店"),
    (Outcome("empty"), "hotel_no_quote", "飞猪暂时没有可用的参考价，你可以自己选酒店或填写已订酒店"),
    (Outcome("ok", {"hotels": [hotel("no-price", None)]}),
     "hotel_no_quote", "飞猪暂时没有可用的参考价，你可以自己选酒店或填写已订酒店"),
    (Outcome("ok", {"hotels": [hotel("outside", 10000, lon=115.4, crs="unknown")]}),
     "hotel_no_usable_location", "查到价格的酒店还缺位置资料，暂时排不进行程。你可以自己选酒店或填写已订酒店"),
    (Outcome("ok", {"hotels": [hotel("over-budget", 30000, basis="display_reference")]}),
     "hotel_over_budget", "按当前价格估算，查到的酒店最便宜每晚 ¥300，预算还差约 ¥200。可以提高预算，或自己选择、填写已订酒店"),
])
def test_missing_hotel_reports_the_actual_reason(planning_sessions, outcome, reason, message):
    job = setup_job(planning_sessions, trip_document(budget=budget(10000)))
    result, candidate = run_job(planning_sessions, Hotels(planning_sessions, outcome), job.job_id)
    assert result.business_result == "need_user_info" and candidate is None
    need = next(row for row in result.result_ref["needs"] if row["field"] == "overnights")
    assert need["nights"] == [str(DAY)] and need["lodging_reason"] == reason
    assert need["message"] == message
    if reason == "hotel_over_budget":
        assert (need["cheapest_minor"], need["shortfall_minor"]) == (30000, 20000)
    with planning_sessions() as session:
        assert session.get(ProviderSnapshot, UUID(need["provider_snapshot_id"])).status == outcome.status


def test_planning_reports_past_hotel_night_with_snapshot(planning_sessions, tmp_path):
    job = setup_job(planning_sessions)
    today = datetime.combine(DAY + timedelta(days=1), time(8), UTC)
    runner = Mock(side_effect=AssertionError("A past hotel search must not start the CLI"))
    hotels = FlyAIProvider(SnapshotStore(planning_sessions, now=lambda: today), settings(fake_cli(tmp_path)), runner=runner)

    result, candidate = run_job(planning_sessions, hotels, job.job_id)

    assert result.business_result == "need_user_info" and candidate is None
    need = next(row for row in result.result_ref["needs"] if row["field"] == "overnights")
    assert need["nights"] == [str(DAY)] and need["lodging_reason"] == "hotel_night_in_past"
    assert need["message"] == "该晚已过，无法查询在售酒店，可选择“我已订好”"
    with planning_sessions() as session:
        snapshot = session.get(ProviderSnapshot, UUID(need["provider_snapshot_id"]))
        assert snapshot.status == "out_of_range" and snapshot.error["code"] == "check_in_in_past"
    runner.assert_not_called()


@pytest.mark.parametrize("kind", ["hotel_candidate", "user_booked"])
def test_replacement_regenerates_the_route_and_keeps_user_choice(planning_sessions, kind):
    job = setup_job(planning_sessions, trip_document(budget=budget(30000)))
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("primary", 14000),
        hotel("alternate", 11050, lon=114.38, basis="display_reference")]}))
    _, candidate = run_job(planning_sessions, hotels, job.job_id)
    option = candidate.days[0]["overnight"]["alternatives"][0]
    with planning_sessions.begin() as session:
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(
            expected_lodging_revision=0, kind=kind, place=option["place"], quote=option["quote"],
            provider_snapshot_id=option["provider_snapshot_id"], provenance={"channel": "plan_preview"}))
        regeneration = enqueue(session, [], trip_id=job.trip_id)
    _, updated = run_job(planning_sessions, hotels, regeneration.job_id)
    assert len(hotels.calls) == 1 and updated.status == "confirmable"
    assert updated.days[0]["end"] == updated.days[1]["start"]
    assert updated.days[0]["end"]["label"] == "alternate"
    stay = updated.days[0]["overnight"]
    assert stay["selection"] == "selected" and stay["booked"] == (kind == "user_booked")
    assert stay["quote"]["price_basis"] == "display_reference"


@pytest.fixture
def confirmed_stays(planning_sessions, monkeypatch):
    before = DAY - timedelta(days=1)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("09:00", before))
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: before)

    def create(count=2, cap=25000):
        doc = trip_document(count, budget={**budget(cap), "strength": "hard"})
        job = setup_job(planning_sessions, doc)
        hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("original", 10000)]}))
        result, candidate = run_job(planning_sessions, hotels, job.job_id)
        assert candidate and candidate.status == "confirmable", result.result_ref
        with planning_sessions() as session:
            receipt, _ = confirm(session, job.trip_id, OWNER["X-BL-Owner"], frozen_body(session, candidate))
            return receipt.itinerary_version

    return create


def extend_to_three_days(client, version):
    edit = patch(client, {"trip_id": version.trip_id}, [change("dates", trip_document(3)["dates"]["value"])])
    return UUID(edit["adjustment"]["job_id"])


def test_replan_extending_trip_recommends_only_the_new_night(client, planning_sessions, confirmed_stays):
    version = confirmed_stays()
    job_id = extend_to_three_days(client, version)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [
        hotel("too-expensive", 16000), hotel("new", 15000, lon=114.36)]}))
    result, candidate = run_job(planning_sessions, hotels, job_id)
    assert result.kind == "replan" and result.business_result == "feasible", (result.error, result.result_ref)
    assert candidate.status == "confirmable" and not result.result_ref["needs"]
    second, third = DAY + timedelta(days=1), DAY + timedelta(days=2)
    assert hotels.calls == [(second, third, 2)]
    first_day, second_day, third_day = candidate.days
    assert first_day["overnight"] == version.content["days"][0]["overnight"]
    assert first_day["end"] == second_day["start"]
    stay = second_day["overnight"]
    assert stay["selection"] == "system_recommended" and stay["hotel_id"] == "new"
    assert second_day["end"] == third_day["start"] and second_day["end"]["label"] == "new"
    assert sorted((row["night"], row["amount_minor"]) for row in candidate.costs["items"] if "night" in row) == [
        (str(DAY), 10000), (str(second), 15000)]
    with planning_sessions() as session:
        snapshot = session.get(PlanningInputSnapshot, result.input_snapshot_id)
        assert not snapshot.replan_scope.get("overnight_nights")
        assert snapshot.fact_snapshot["planner_input"]["cost_rules"]["fixed_minor"] == 25000
        receipt, _ = confirm(session, result.trip_id, OWNER["X-BL-Owner"], frozen_body(session, candidate))
        assert receipt.itinerary_version.content["days"][1]["overnight"]["selection"] == "selected"


@pytest.mark.parametrize("kind", ["hotel_candidate", "user_booked"])
def test_replan_uses_chosen_stay_without_hotel_search(client, planning_sessions, confirmed_stays, kind):
    from tests.test_lodging import lodging_body

    version = confirmed_stays()
    response = client.put(f"/api/v2/trips/{version.trip_id}/overnights/{DAY}", headers=OWNER,
                          json=lodging_body(revision=1, kind=kind, quote={"amount_minor": 13000, "known": True}))
    assert response.status_code == 200, response.text
    hotels = Hotels(planning_sessions, Outcome("empty"))
    result, candidate = run_job(planning_sessions, hotels, UUID(response.json()["adjustment"]["job_id"]))
    assert not hotels.calls and result.business_result == "feasible"
    assert candidate.day["overnight"]["kind"] == kind
    assert candidate.costs["by_category"]["lodging"]["known_total_minor"] == 13000


def test_replan_replaces_cleared_night_once_and_preserves_other_days(client, planning_sessions, confirmed_stays):
    version = confirmed_stays(3)
    second, third = DAY + timedelta(days=1), DAY + timedelta(days=2)
    response = client.delete(f"/api/v2/trips/{version.trip_id}/overnights/{second}", headers=OWNER,
                             params={"expected_lodging_revision": 1})
    assert response.status_code == 200, response.text
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("replacement", 15000, lon=114.36)]}))
    result, candidate = run_job(planning_sessions, hotels, UUID(response.json()["adjustment"]["job_id"]))
    assert result.scope["dates"] == [str(second), str(third)] and hotels.calls == [(second, third, 2)]
    assert candidate and candidate.status == "confirmable", result.result_ref
    first_day, second_day, third_day = candidate.days
    assert first_day == version.content["days"][0]
    assert second_day["overnight"]["hotel_id"] == "replacement"
    assert second_day["end"] == third_day["start"] and second_day["end"]["label"] == "replacement"
    assert candidate.costs["by_category"]["lodging"] == {"known_count": 2, "unknown_count": 0, "known_total_minor": 25000}


@pytest.mark.parametrize("count,cap,shortfall", [
    (2, 25000, 3100),  # 沿用第一晚 100 元，第二晚可用 150 元。
    (1, 12000, 24100),  # 先为第二晚预留 180.01 元，第一晚可用 -60.01 元。
])
def test_replan_over_budget_details_reach_job_api(client, planning_sessions, confirmed_stays, count, cap, shortfall):
    version = confirmed_stays(count, cap)
    job_id = extend_to_three_days(client, version)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("costly", 26000), hotel("lowest", 18001)]}))
    result, candidate = run_job(planning_sessions, hotels, job_id)
    assert result.business_result == "need_user_info" and candidate is None
    night = str(DAY + timedelta(days=count - 1))
    response = client.get(f"/api/v2/planning-jobs/{job_id}", headers=OWNER)
    assert response.status_code == 200, response.text
    refs = response.json()["result_ref"]
    need = next(row for row in refs["needs"] if row["field"] == "overnights" and row["date"] == night)
    assert need in refs["gaps"] and need in result.result_ref["needs"]
    assert need["reason"] == "overnights_required" and need["nights"] == [night]
    assert need["lodging_reason"] == "hotel_over_budget"
    assert (need["cheapest_minor"], need["shortfall_minor"]) == (18001, shortfall)
    assert need["message"] == (f"按当前价格估算，查到的酒店最便宜每晚 ¥181，预算还差约 ¥{shortfall // 100}。"
                               "可以提高预算，或自己选择、填写已订酒店")


def test_reextended_trip_counts_the_stay_it_brings_back(client, planning_sessions, confirmed_stays):
    # 缩短成一天并确认，再延长到三天：第一晚原有的住宿重新算进行程，费用和新推荐的第二晚一起计。
    version = confirmed_stays(cap=30000)
    edit = patch(client, {"trip_id": version.trip_id}, [change("dates", trip_document(1)["dates"]["value"])])
    result, candidate = run_job(planning_sessions, Hotels(planning_sessions, Outcome("empty")), UUID(edit["adjustment"]["job_id"]))
    assert candidate and candidate.status == "confirmable", result.result_ref
    with planning_sessions() as session:
        shorter, _ = confirm(session, version.trip_id, OWNER["X-BL-Owner"], frozen_body(session, candidate))
    job_id = extend_to_three_days(client, shorter.itinerary_version)
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("new", 15000, lon=114.36)]}))
    result, candidate = run_job(planning_sessions, hotels, job_id)
    assert candidate and candidate.status == "confirmable", result.result_ref
    assert sorted((row["night"], row["amount_minor"]) for row in candidate.costs["items"] if "night" in row) == [
        (str(DAY), 10000), (str(DAY + timedelta(days=1)), 15000)]


def test_resumed_replan_still_counts_the_recommended_stay(client, planning_sessions, confirmed_stays):
    # 重排补齐资料后继续生成（任务类型变成继续），仍只查范围内的晚上，推荐的住宿照样计费。
    job_id = extend_to_three_days(client, confirmed_stays())
    with planning_sessions.begin() as session:
        session.get(PlanningJob, job_id).kind = "resume_after_facts"
    hotels = Hotels(planning_sessions, Outcome("ok", {"hotels": [hotel("new", 15000, lon=114.36)]}))
    result, candidate = run_job(planning_sessions, hotels, job_id)
    assert candidate and candidate.status == "confirmable", result.result_ref
    assert hotels.calls == [(DAY + timedelta(days=1), DAY + timedelta(days=2), 2)]
    assert candidate.costs["by_category"]["lodging"]["known_total_minor"] == 25000


def test_replan_without_hotel_provider_keeps_original_gap(client, planning_sessions, confirmed_stays):
    job_id = extend_to_three_days(client, confirmed_stays())
    result, candidate = run_job(planning_sessions, None, job_id)
    assert result.business_result == "need_user_info" and candidate is None
    need, = [row for row in result.result_ref["needs"] if row["field"] == "overnights"]
    assert need["reason"] == "overnights_required" and need["nights"] == [str(DAY + timedelta(days=1))]
    assert "lodging_reason" not in need and "message" not in need


def test_nonconsecutive_replan_dates_do_not_trigger_hotel_lookup():
    hotels, before_query = Mock(), Mock()
    dates = [DAY, DAY + timedelta(days=2)]
    assert search_missing(dates, trip_document(3), {}, hotels, before_query) == ({}, {})
    hotels.flyai_hotel_search.assert_not_called()
    before_query.assert_not_called()


def test_budget_uses_party_remaining_costs_and_reserves_the_second_night():
    dates = [str(DAY + timedelta(days=index)) for index in range(3)]
    first = {"lon": 114.34, "lat": 34.8, "coordinate_system": "gcj02"}
    last = {**first, "lon": 114.36}
    days = [{"date": day, "start": first, "end": first, "activities": [
        {"place": last, "kind": "visit"}]} for day in dates]

    def option(name, price, *, lon=114.35, rating=4, stars=3):
        return {"hotel_id": name, "quote": {"amount_minor": price}, "place": {**first, "lon": lon},
                "rating": rating, "stars": stars, "provider_snapshot_id": "snapshot"}

    options = {dates[0]: [option("costly", 25000, rating=5), option("lower-rating", 13000),
                          option("lower-star", 13000, rating=4.8), option("best", 13000, rating=4.8, stars=4),
                          option("far", 3000, lon=114.41, rating=5)],
               dates[1]: [option("night-two", 10000)]}
    costs = {"items": [{"category": "tickets", "amount_minor": 3000, "known": True}]}
    doc = trip_document(3, budget=budget(15000, per="person", categories=("lodging", "tickets")))
    selected, failures = recommend(options, days, doc, {"records": []}, costs)
    assert not failures and [row["hotel_id"] for row in selected] == ["best", "night-two"]
    excluded = trip_document(3, budget=budget(1, categories=("tickets",)))
    selected, failures = recommend(options, days, excluded, {"records": []}, costs)
    assert not failures and len(selected) == 2
    limited = trip_document(3, budget=budget(9999))
    selected, failures = recommend(options, days, limited, {"records": []}, costs)
    assert not selected
    first, second = (failures[night] for night in dates[:2])
    assert (first["cheapest_minor"], first["shortfall_minor"]) == (3000, 3100)
    assert (second["cheapest_minor"], second["shortfall_minor"]) == (10000, 100)


def test_a_paid_night_is_left_for_the_visitor():
    dates = [str(DAY + timedelta(days=index)) for index in range(4)]
    place = {"lon": 114.35, "lat": 34.8, "coordinate_system": "gcj02"}
    days = [{"date": day, "start": place, "end": place, "activities": []} for day in dates]

    def option(name, price):
        return {"hotel_id": name, "quote": {"amount_minor": price}, "place": place, "rating": 4, "stars": 3,
                "provider_snapshot_id": "snapshot"}

    def payment(amount, covered, **extra):
        return {"expense_id": str(uuid4()), "expense_revision": 1, "kind": "payment", "amount_minor": amount,
                "covered_dates": covered, "covered_item_id": None, "category": "lodging",
                "payment_scope": "full", "outstanding_minor": None, **extra}

    # 预算 250 元，第一晚已按入住日期付过 100 元（已从预算里扣掉）：这晚不另挑，请游客选已订的那家；
    # 第二晚照常在剩下的 150 元里挑。
    options = {dates[0]: [option("paid", 10000)], dates[1]: [option("second", 15000)]}
    selected, failures = recommend(options, days, trip_document(4, budget=budget(25000)),
                                   {"records": [payment(10000, [dates[0]])]}, {"items": []})
    assert [row["hotel_id"] for row in selected] == ["second"]
    assert failures == {dates[0]: {"lodging_reason": "hotel_night_paid", "message": LODGING_MESSAGES["hotel_night_paid"],
                                   "provider_snapshot_id": "snapshot"}}
    # 部分付款还欠着、一笔付款跨两晚：涉及的晚上都不另挑。
    options = {night: [option(night, 5000)] for night in dates[:3]}
    records = [payment(5000, [dates[0]], payment_scope="partial", outstanding_minor=10000),
               payment(30000, dates[1:3])]
    selected, failures = recommend(options, days, trip_document(4, budget=budget(30000)), {"records": records},
                                   {"items": []})
    assert not selected and {night: row["lodging_reason"] for night, row in failures.items()} == dict.fromkeys(
        dates[:3], "hotel_night_paid")
    # 退完款的付款不算。
    paid_then_refunded = payment(10000, [dates[0]])
    refunded = [paid_then_refunded, {**paid_then_refunded, "expense_id": str(uuid4()), "expense_revision": 2,
                                     "kind": "refund", "refund_of_expense_id": paid_then_refunded["expense_id"]}]
    selected, failures = recommend({dates[0]: [option("again", 10000)]}, days, trip_document(4, budget=budget(25000)),
                                   {"records": refunded}, {"items": []})
    assert [row["hotel_id"] for row in selected] == ["again"] and not failures


def test_over_budget_without_a_full_trial_gives_no_figures():
    dates = [str(DAY + timedelta(days=index)) for index in range(2)]
    place = {"lon": 114.35, "lat": 34.8, "coordinate_system": "gcj02"}
    days = [{"date": day, "start": place, "end": place, "activities": []} for day in dates]
    costly = {dates[0]: [{"hotel_id": "costly", "quote": {"amount_minor": 30000}, "place": place, "rating": 4,
                          "stars": 3, "provider_snapshot_id": "snapshot"}]}
    # 试排没排出来、费用不全时，只说超预算，不报可能算错的差额。
    selected, failures = recommend(costly, days, trip_document(2, budget=budget(15000)), {"records": []},
                                   {"items": []}, exact=False)
    assert not selected and "cheapest_minor" not in failures[dates[0]] and "shortfall_minor" not in failures[dates[0]]
    assert failures[dates[0]]["message"] == LODGING_MESSAGES["hotel_over_budget"]


def test_stay_legs_are_left_out_of_the_lodging_budget():
    from bianliang.planning.service import without_stay_legs

    first, second = str(DAY), str(DAY + timedelta(days=1))
    days = [{"date": first, "transfers": [{"from_activity_id": None, "to_activity_id": "a"},
                                          {"from_activity_id": "a", "to_activity_id": "b"},
                                          {"from_activity_id": "b", "to_activity_id": None}]},
            {"date": second, "transfers": [{"from_activity_id": None, "to_activity_id": "c"},
                                           {"from_activity_id": "c", "to_activity_id": None}]}]
    kept = without_stay_legs(days, {first: []})
    assert kept[0]["transfers"] == days[0]["transfers"][:2] and kept[1]["transfers"] == days[1]["transfers"][1:]


class NightlyHotels(Hotels):
    def flyai_hotel_search(self, check_in, check_out, adults):
        self.calls.append((check_in, check_out, adults))
        return self.store.query("flyai", "hotel_search", {"check_in": str(check_in), "check_out": str(check_out), "adults": adults},
                                Source(name="synthetic", endpoint_path="fixture"), timedelta(0), lambda: self.outcome[check_in])


def test_a_night_whose_hotel_query_failed_still_drops_its_stay_legs(planning_sessions, monkeypatch):
    # 第一晚查酒店失败、第二晚查到：两晚的临时起终点都会被住宿替换，都不算进挑住宿时的预算。
    from bianliang.planning import service

    seen = []
    original = service.without_stay_legs
    monkeypatch.setattr(service, "without_stay_legs", lambda days, nights: seen.append(list(nights)) or original(days, nights))
    first, second = DAY, DAY + timedelta(days=1)
    hotels = NightlyHotels(planning_sessions, {first: failure("timeout", "timeout"),
                                               second: Outcome("ok", {"hotels": [hotel("second", 10000)]})})
    job = setup_job(planning_sessions, trip_document(3, budget=budget(50000)))
    run_job(planning_sessions, hotels, job.job_id)
    assert [call[0] for call in hotels.calls] == [first, second]
    assert seen == [[str(first), str(second)]]


def test_progress_counts_hotel_search_and_its_route_lookups_under_lodging(planning_sessions):
    from bianliang.jobs.service import job_view

    job = setup_job(planning_sessions)
    seen = []

    def observe(label):
        with planning_sessions() as session:
            progress = job_view(session, session.get(PlanningJob, job.job_id)).progress
        extra = getattr(progress, "for_lodging" if getattr(progress, "stage", None) == "routes" else "started_at", None)
        seen.append((label, progress.stage if progress else None, extra))

    class ObservedHotels(Hotels):
        def flyai_hotel_search(self, *args):
            observe("hotel")
            return super().flyai_hotel_search(*args)

    class ObservedRoutes(FixtureTransferProvider):
        def estimate(self, origin, destination, modes, day):
            observe("route")
            return super().estimate(origin, destination, modes, day)

    hotels = ObservedHotels(planning_sessions, Outcome("ok", {"hotels": [hotel("mid", 20000)]}))
    result, _ = run_job(planning_sessions, hotels, job.job_id, provider=ObservedRoutes(default_minutes=5))
    assert result.business_result == "feasible", (result.business_result, result.error)
    assert seen[0] == ("hotel", "solve", None)
    routes = [row for row in seen if row[0] == "route"]
    assert ("route", "routes", True) in routes and routes[-1] == ("route", "routes", False)
    assert routes.index(("route", "routes", False)) > routes.index(("route", "routes", True))
