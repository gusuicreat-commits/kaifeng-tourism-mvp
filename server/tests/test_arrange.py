from collections import Counter
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from bianliang.accounts.models import GuestIdentity
from bianliang.arrange import api
from bianliang.arrange.catalog import STARTERS, Starter, starter_sets
from bianliang.arrange.models import ArrangeReceipt
from bianliang.content.models import OpeningRule, Place, ShowSession
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.main import app
from bianliang.planning.transfers import Estimate, FixtureTransferProvider, Gap
from bianliang.requirements.models import RequirementRevision
from bianliang.workspace.models import BasketItem, InterestSnapshot
from tests.assistant_helpers import req, send
from tests.planning_helpers import DAY, PlanningCatalog, at
from tests.s3_helpers import BUDGET, change, patch, requirements
from tests.test_workspace import OWNER, confirm, create_trip, put_item, read_trip


def group(key, duration, items, tag="classic", period="daytime"):
    return Starter(set_id=key, title=key, area="龙亭", duration_class=duration, time_of_day=period, tags=[tag],
                   items=[{"item_id": item, "group": "eat" if item.startswith("vendor:") else "play"} for item in items],
                   reason="沿路游览。")


PARK = "place:qmg"
STATION = {"place_id": "station", "label": "开封北站", "coordinate_system": "unknown"}
SAMPLE = [group("three", "half_day", [PARK, "place:b", "place:c"]), group("short", "2h", [PARK, "place:b"]),
          group("stage", "half_day", [PARK, "program:show"], "show"),
          group("food", "half_day", ["place:d", "vendor:shop"], "food", "any"),
          group("night", "2h", ["place:night"], "night", "evening")]


@pytest.fixture
def arrange(client, db_session):
    catalog = PlanningCatalog(db_session)
    for identity in ("qmg", "b", "c", "d", "night", "station", "cafe"):
        place = catalog.place(identity, "scenic" if identity == "qmg" else "poi")
        place.suggested_stay_min = 20
        for day in (DAY, DAY + timedelta(days=1)):
            if identity == "night":
                catalog.opening(identity, "17:30", "23:00", day=day)
            else:
                catalog.opening(identity, "08:00", "19:00", day=day, last="17:00")
    catalog.program("show", "qmg", "10:10", "10:40")
    catalog.vendor("shop", "cafe")
    db_session.flush()
    trip = create_trip(client)
    provider = FixtureTransferProvider(default_minutes=5)
    app.dependency_overrides.update({starter_sets: lambda: SAMPLE, api.local_now: lambda: at("15:07"),
                                    api.travel_source: lambda: lambda start, public_points: provider})
    return trip, provider


def request(client, trip, action, payload=None, *, status=200, headers=OWNER):
    path = f"/api/v2/trips/{trip['trip_id']}/arrange/{action}"
    result = client.get(path, headers=headers) if payload is None else client.post(path, json=payload, headers=headers)
    assert result.status_code == status, result.text
    assert result.headers["cache-control"] == "private, no-store"
    return result.json()


def preview(client, trip, set_id=None, replacements=None, **inputs):
    # 钉住某一组：按出发那天记在 picks 里。
    if set_id:
        inputs.setdefault("picks", {})[inputs["date"]] = {"set_id": set_id, "replacements": replacements or {}}
    return request(client, trip, "card/preview", {"inputs": inputs})


def submission(card):
    return {"card_id": card["card_id"], "submission_id": str(uuid4()), "inputs": card["inputs"]}


def counts(db_session):
    return tuple(db_session.scalar(select(func.count()).select_from(model)) for model in
                 (RequirementRevision, BasketItem, InterestSnapshot, PlanningJob, ArrangeReceipt))


def test_empty_half_day_submit_then_lost_response(client, db_session, arrange):
    trip, _ = arrange
    tomorrow = str(DAY + timedelta(days=1))
    card = preview(client, trip, date=tomorrow, duration="half_day")
    assert counts(db_session) == (0, 0, 0, 0, 0)
    assert card["days"][0]["window"] == {"start": "09:00", "end": "13:00"}
    assert card["options"]["party_size"] == [1, 2, 3, "more"]
    assert card["start_point"] is None and card["start_label"] == "从首个景点开始游玩"
    assert card["end_point"] is None and card["end_label"] == "在最后一个景点结束"
    assert card["days"][0]["recommendation"]["set_id"] == "three"
    assert all(item["reason"] for item in card["days"][0]["recommendation"]["items"])
    body = submission(card)
    first = request(client, trip, "submit", body)
    assert first == request(client, trip, "submit", body)
    assert first["job"]["kind"] == "initial" and len(first["added_items"]) == 3
    assert counts(db_session) == (1, 3, 1, 1, 1)
    detailed = read_trip(client, trip)
    # 采纳的推荐记为必去（用户 11-29 定），来源是小汴梁推荐。
    adopted = detailed["basket"]["play"]["must"]
    assert len(adopted) == 3 and all(row["source"] == "assistant_recommended" for row in adopted)
    assert detailed["basket"]["play"]["want"] == []
    assert detailed["needs_interest_confirmation"] is False
    fields = requirements(client, trip)
    assert fields["missing_key_requirements"] == [] and fields["revision"] == first["requirement_revision"] == 1
    for name in ("dates", "day_windows", "party", "start_point", "end_point", "budget"):
        assert fields["fields"][name]["provenance"] == {"channel": "card"}
    assert fields["fields"]["budget"]["state"] == "unlimited" and fields["fields"]["meal_authorizations"]["state"] == "unset"
    stale = request(client, trip, "submit", submission(card), status=409)
    assert stale["detail"] == "arrange_card_stale" and stale["card"]["state"] == "ready"
    assert counts(db_session) == (1, 3, 1, 1, 1)


def test_card_preview_reads_other_trips_public_routes_without_http(client, db_session, arrange, monkeypatch):
    from datetime import time
    import httpx

    from bianliang.planner.contract import Location
    from bianliang.providers.amap import AmapTransferProvider
    from bianliang.providers.models import ProviderSnapshot
    from bianliang.providers.service import ProviderService
    from bianliang.providers.snapshots import SnapshotStore
    from bianliang.workspace.models import Trip
    from tests.provider_helpers import settings, success_response

    trip, _ = arrange
    writer = Trip(owner_ref="another-owner")
    db_session.add(writer)
    places = []
    for index, identity in enumerate(("qmg", "b", "c")):
        place = db_session.get(Place, identity)
        place.longitude, place.latitude, place.coordinate_system = 114.34 + index * .002, 34.8, "gcj02"
        places.append(Location(loc_id=f"place:{identity}", place_id=identity, label=identity,
                               lon=place.longitude, lat=place.latitude, coordinate_system="gcj02"))
    db_session.flush()
    day = DAY + timedelta(days=1)
    requests = []

    def upstream(request):
        requests.append(request)
        return success_response(request)

    with httpx.Client(transport=httpx.MockTransport(upstream)) as http:
        def service(store):
            return ProviderService(store, settings=settings(), client=http)

        routes = AmapTransferProvider(service(SnapshotStore(session=db_session, trip_id=writer.trip_id)).amap,
                                      departure_time=time(9))
        for first, second in zip(places, [*places[1:], places[0]]):
            routes.estimate(first, second, ["walk"], day)
        assert len(requests) == 3
        del app.dependency_overrides[api.travel_source]
        app.dependency_overrides[starter_sets] = lambda: [SAMPLE[0]]
        monkeypatch.setattr(api, "ProviderService", service)
        card = preview(client, trip, date=str(day), duration="half_day", transport_modes=["walk"])
    assert card["days"][0]["recommendation"]["set_id"] == "three"
    assert len(requests) == 3
    assert db_session.scalar(select(func.count()).select_from(ProviderSnapshot)) == 3


@pytest.mark.parametrize("mode", ["adopt", "exclude", "replace"])
def test_arrange_date_consumes_pending_period_and_replays_receipt(client, arrange, monkeypatch, mode):
    trip, _ = arrange
    monkeypatch.setattr("bianliang.workflow.service.local_today", lambda: DAY)
    tomorrow = str(DAY + timedelta(days=1))
    message = "明天下午我们自己随便转转，不用排"
    send(client, {"requirement_changes": [req("day_windows", {"overrides": {tomorrow: {"end": "12:00"}}}, message)]},
         trip=trip["trip_id"], text=message)
    assert requirements(client, trip)["pending_free_periods"] == [{"date": tomorrow, "label": "11月18日下午",
                                                                 "window": {"start": "09:00", "end": "12:00"}}]
    day = str(DAY) if mode == "exclude" else tomorrow
    inputs = {"start": "09:00", "end": "13:00"} if mode == "replace" else {}
    card = preview(client, trip, date=day, **inputs)
    assert card["can_submit"]
    if mode == "adopt":
        assert card["days"][0]["window"] == {"start": "09:00", "end": "12:00"}
    body = submission(card)
    result = request(client, trip, "submit", body)
    assert result == request(client, trip, "submit", body)
    assert result["free_period_notices"] == {
        "adopt": ["按你之前说的，11月18日下午不安排。"],
        "exclude": ["你之前说的 11月18日下午自己安排不在这次的日期里，没有采用。"],
        "replace": [],
    }[mode]
    view = requirements(client, trip)
    assert view["pending_free_periods"] == []
    assert view["fields"]["day_windows"]["value"]["overrides"] == {day: card["days"][0]["window"]}


@pytest.mark.parametrize(("second", "middle", "outbound", "expected", "minutes"), [
    (45, 10, 15, "too_long", 160), (20, 5, 15, "too_long", 130),
    (20, 5, 5, None, 120), (20, 5, 6, "too_long", 121),
])
def test_station_round_trip_boundary(client, db_session, arrange, second, middle, outbound, expected, minutes):
    trip, provider = arrange
    db_session.get(Place, "qmg").suggested_stay_min = 45
    db_session.get(Place, "b").suggested_stay_min = second
    db_session.get(OpeningRule, f"open:b:{DAY}").last_entry_at = at("18:00")
    provider.estimates.update({pair: Estimate(duration, "walk", {}) for pair, duration in [
        (("place:station", PARK), outbound), ((PARK, "place:b"), middle), (("place:b", "place:station"), 15)]})
    card = preview(client, trip, date=str(DAY), start="16:00", arrive_by="18:00", party_size=2,
                   start_point=STATION, end_point=STATION, set_id="short")
    assert card["days"][0]["window"] == {"start": "16:00", "end": "18:00"} and card["start_point"] == card["end_point"]
    assert card["start_point"]["place_id"] == "station" and "按 2 人、成人票估算。" in card["notes"]
    assert 45 + second + middle + outbound + 15 + 30 == minutes
    if expected:
        assert card["days"][0]["recommendation"] is None and card["days"][0]["rejected_sets"]["short"] == expected
    else:
        assert card["days"][0]["recommendation"]["finish_by"] == "18:00"


def test_replace_one_adopt_and_add_original_in_detailed_mode(client, arrange):
    trip, _ = arrange
    card = preview(client, trip, date=str(DAY), duration="half_day")
    options = request(client, trip, "alternatives", {"inputs": card["inputs"], "item_id": "place:b", "date": card["dates"]["start_date"]})["alternatives"]
    assert 1 <= len(options) <= 5
    for item in options:
        selected = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {
            "picks": {str(DAY): {"set_id": item["set_id"], "replacements": item["replacements"]}}}})
        assert selected["days"][0]["recommendation"]["items"][1]["item_id"] == item["item_id"]
    replacement = next(row for row in options if row["item_id"] == "place:d")
    changed = preview(client, trip, **{**card["inputs"], "picks": {}}, set_id="three", replacements=replacement["replacements"])
    back = request(client, trip, "alternatives", {"inputs": changed["inputs"], "item_id": "place:d", "date": changed["dates"]["start_date"]})["alternatives"]
    assert "place:b" in [row["item_id"] for row in back]
    result = request(client, trip, "submit", submission(changed))
    assert [row["item_id"] for row in result["added_items"]] == [PARK, "place:d", "place:c"]
    detailed = put_item(client, read_trip(client, trip), "place:b")
    assert detailed["basket"]["play"]["want"][-1]["source"] == "user"


def test_preserve_manual_and_reject_stale_card(client, db_session, arrange):
    trip, _ = arrange
    first = preview(client, trip, date=str(DAY), duration="half_day")
    manual = put_item(client, trip, PARK, priority="must", rank=3)
    before = counts(db_session)
    stale = request(client, trip, "submit", submission(first), status=409)
    assert stale["detail"] == "arrange_card_stale" and counts(db_session) == before
    assert stale["card"]["pending_changes"][0]["after"]["priority"] == "must"
    card = preview(client, trip, date=str(DAY), duration="half_day")
    assert PARK in [row["item_id"] for row in card["days"][0]["recommendation"]["items"]]
    result = request(client, trip, "submit", submission(card))
    assert PARK not in [row["item_id"] for row in result["added_items"]]
    kept = {row["item_id"]: row for row in read_trip(client, trip)["basket"]["play"]["must"]}
    assert kept[PARK] == next(row for row in manual["basket"]["play"]["must"] if row["item_id"] == PARK)
    assert all(kept[row["item_id"]]["source"] == "assistant_recommended" for row in result["added_items"])


def test_start_named_in_chat_without_location_waits_for_a_point_or_the_first_stop(client, arrange):
    # The named start cannot anchor the route: the card recommends from the first stop but is not submitted until
    # the visitor picks a point or chooses the first stop, which then replaces the name.
    trip, _ = arrange
    patch(client, trip, [change("start_point", {"label": "开封站", "coordinate_system": "unknown"})])
    tomorrow = str(DAY + timedelta(days=1))
    card = preview(client, trip, date=tomorrow, duration="half_day")
    assert card["days"][0]["recommendation"]["set_id"] == "three" and card["start_point"] is None and card["start_label"] is None
    assert "start_point" not in card["known"] and card["can_submit"] is False
    assert {"field": "start_point", "suggestion": None} in card["pending_fields"]
    assert request(client, trip, "submit", submission(card), status=422)["detail"] == "arrange_inputs_incomplete"
    picked = preview(client, trip, date=tomorrow, duration="half_day", start_point=STATION)
    assert picked["can_submit"] and picked["start_label"] == "你选的起点" and picked["end_point"]["place_id"] == "station"
    # 具体起点 + 在最后一个景点结束：终点不固定，不能再按最晚到达核对
    last = preview(client, trip, date=tomorrow, duration="half_day", start_point=STATION, end_point="last_stop")
    assert last["can_submit"] and last["start_point"]["place_id"] == "station"
    assert last["end_point"] is None and last["end_label"] == "在最后一个景点结束"
    assert request(client, trip, "card/preview", {"inputs": {
        "date": tomorrow, "arrive_by": "18:00", "start_point": STATION, "end_point": "last_stop"}},
        status=422)["detail"] == "arrive_by_requires_endpoint"
    first = preview(client, trip, date=tomorrow, duration="half_day", start_point="first_stop", end_point="same")
    assert first["can_submit"] and first["start_point"] is first["end_point"] is None
    request(client, trip, "submit", submission(first))
    stored = requirements(client, trip)["fields"]
    reopened = request(client, trip, "card")
    for name in ("start_point", "end_point"):
        assert stored[name]["state"] == reopened["known"][name]["state"] == "unlimited"
        assert stored[name]["value"] is reopened[name] is None
    assert reopened["start_label"] == "从首个景点开始游玩" and reopened["end_label"] == "在最后一个景点结束"


def test_end_named_in_chat_without_location_waits_for_a_point_or_the_start(client, arrange):
    trip, _ = arrange
    patch(client, trip, [change("end_point", {"label": "开封站", "coordinate_system": "unknown"})])
    tomorrow = str(DAY + timedelta(days=1))
    card = preview(client, trip, date=tomorrow, duration="half_day")
    assert card["can_submit"] is False and card["end_point"] is None and card["end_label"] is None
    assert card["start_label"] == "从首个景点开始游玩" and {"field": "end_point", "suggestion": None} in card["pending_fields"]
    same = preview(client, trip, date=tomorrow, duration="half_day", end_point="same")
    assert same["can_submit"] and same["end_point"] is same["start_point"] is None and same["end_label"] == "在最后一个景点结束"
    # Returning to the start by a latest time: the start is the end the arrival time applies to.
    back = preview(client, trip, date=tomorrow, start="16:00", arrive_by="18:00", start_point=STATION, end_point="same")
    assert back["end_point"] == back["start_point"] and back["start_point"]["place_id"] == "station"
    assert back["days"][0]["window"] == {"start": "16:00", "end": "18:00"}
    # Third 12-08 review: on a two-day trip the first day ends at the hotel, so a latest arrival is for the return day only.
    patch(client, trip, [change("dates", {"start_date": tomorrow, "end_date": str(DAY + timedelta(days=2))})])
    for end_point in ("same", STATION):
        both = preview(client, trip, date=tomorrow, start="16:00", arrive_by="18:00", start_point=STATION, end_point=end_point)
        assert both["dates"] == {"start_date": tomorrow, "end_date": str(DAY + timedelta(days=2))}
        assert [row["window"] for row in both["days"]] == [{"start": "16:00", "end": "21:30"}, {"start": "16:00", "end": "18:00"}]
        assert both["end_point"]["place_id"] == "station"


def test_ready_multiday_booked_hotel_only_creates_initial_job(client, db_session, arrange):
    trip, _ = arrange
    confirm(client, put_item(client, trip, PARK, priority="must"))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": str(DAY + timedelta(days=1))}),
                         change("start_point", STATION), change("end_point", STATION), change("party", {"size": 2}),
                         change("budget", BUDGET, strength="hard")])
    hotel = client.put(f"/api/v2/trips/{trip['trip_id']}/overnights/{DAY}", headers=OWNER, json={
        "expected_lodging_revision": 0, "kind": "user_booked", "place": STATION, "provenance": {"channel": "card"}})
    assert hotel.status_code == 200, hotel.text
    before = read_trip(client, trip)
    card = request(client, trip, "card")
    assert card["state"] == "ready" and card["days"][0]["recommendation"] is None and card["pending_fields"] == []
    assert card["known"]["budget"]["strength"] == "hard" and card["lodging"][0]["booked"]
    base = counts(db_session)
    request(client, trip, "submit", submission(card))
    assert counts(db_session) == (*base[:3], 1, 1)
    after = read_trip(client, trip)
    for field in ("requirements", "basket_revision", "overnights", "current_interest_snapshot"):
        assert before[field] == after[field]
    assert request(client, trip, "submit", submission(card), status=409)["card"]["state"] == "ready"


def test_shortened_trip_drops_stale_nights_and_assignments(client, db_session, arrange):
    trip, _ = arrange
    second, third = str(DAY + timedelta(days=1)), str(DAY + timedelta(days=2))
    confirm(client, put_item(client, trip, PARK, priority="must"))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": third}),
                         change("start_point", STATION), change("end_point", STATION), change("party", {"size": 2}),
                         change("budget", BUDGET, strength="hard")])
    # 对话里说“第二天”：整趟三天不变。
    assert preview(client, trip, date=second)["dates"] == {"start_date": str(DAY), "end_date": third}
    patch(client, trip, [change("day_assignments", {PARK: third})])
    for night, revision in ((str(DAY), 0), (second, 1)):
        hotel = client.put(f"/api/v2/trips/{trip['trip_id']}/overnights/{night}", headers=OWNER, json={
            "expected_lodging_revision": revision, "kind": "user_booked", "place": {"place_id": "cafe", "label": "旅馆", "coordinate_system": "unknown"}, "provenance": {"channel": "card"}})
        assert hotel.status_code == 200, hotel.text
    # 改成两天：第三天的分日安排作废，第二晚的住处不再当成返程那天的终点。
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second})])
    assert requirements(client, trip)["fields"]["day_assignments"]["value"] == {}
    card = request(client, trip, "card")
    assert card["state"] == "ready" and card["dates"] == {"start_date": str(DAY), "end_date": second}
    request(client, trip, "submit", submission(card))
    job = db_session.scalar(select(PlanningJob).where(PlanningJob.trip_id == trip["trip_id"]))
    nights = db_session.get(PlanningInputSnapshot, job.input_snapshot_id).lodging_snapshot["overnights"]
    assert [row["night_date"] for row in nights] == [str(DAY)]


def test_first_day_start_keeps_its_saved_end(client, arrange):
    trip, _ = arrange
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "18:00"}}})])
    card = preview(client, trip, date=str(DAY), return_date=second)
    # 第一天单独存过 09:00–18:00：卡上只改第一天几点开始，结束仍是 18:00。
    arrived = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [{"start": "14:00", "end": "18:00"}, {"start": "09:00", "end": "21:30"}]
    # 再改“第 2 天起”的开始、时长、结束（页面带上第一天现在的结束）：第一天不动，生成时和预览一致。
    for edit, second_day in (({"start": "10:00", "duration": "day"}, {"start": "10:00", "end": "21:30"}),
                             ({"start": "10:00", "duration": "custom"}, {"start": "10:00", "end": "21:30"}),
                             ({"start": "10:00", "duration": "half_day"}, {"start": "10:00", "end": "14:00"}),
                             ({"start": "10:00", "duration": "2h"}, {"start": "10:00", "end": "12:00"}),
                             ({"end": "20:00", "duration": "custom"}, {"start": "09:00", "end": "20:00"})):
        later = request(client, trip, "card/preview", {"base_inputs": arrived["inputs"], "inputs": {**edit, "day_ends": {str(DAY): "18:00"}}})
        assert [row["window"] for row in later["days"]] == [{"start": "14:00", "end": "18:00"}, second_day]
        assert request(client, trip, "card/preview", {"inputs": later["inputs"]})["card_id"] == later["card_id"]
    # 改成当天往返：这一天仍是 14:00–18:00，不用只管第 2 天起的 20:00。
    single = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {"return_date": str(DAY)}})
    assert [row["window"] for row in single["days"]] == [{"start": "14:00", "end": "18:00"}]
    assert request(client, trip, "card/preview", {"inputs": single["inputs"]})["card_id"] == single["card_id"]
    # 再改第一天几点开始，第一天的结束仍跟着记下的走。
    moved = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {"depart_at": "15:00"}})
    assert moved["days"][0]["window"] == {"start": "15:00", "end": "18:00"}
    # 对话里改每天的时间（不带第一天的结束）就管每一天。
    said = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {"end": "19:00"}})
    assert [row["window"]["end"] for row in said["days"]] == ["19:00", "19:00"] and "day_ends" not in said["inputs"]


def test_first_day_start_keeps_an_end_just_set_on_the_card(client, arrange):
    trip, _ = arrange
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "18:00"}}})])
    card = preview(client, trip, date=str(DAY), return_date=second)
    # 先把每天的结束改成 16:00，再单独改第一天几点开始：第一天仍到 16:00，不退回存的 18:00。
    ended = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"end": "16:00", "duration": "custom"}})
    arrived = request(client, trip, "card/preview", {"base_inputs": ended["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [{"start": "14:00", "end": "16:00"}, {"start": "09:00", "end": "16:00"}]
    assert request(client, trip, "card/preview", {"inputs": arrived["inputs"]})["card_id"] == arrived["card_id"]


def test_now_departure_with_a_saved_first_day_submits_as_previewed(client, arrange):
    trip, _ = arrange
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "18:00"}}})])
    # 第一天存过 18:00 结束，现在出发玩半天：预览和生成按同一个时段，不因回显的出发时间改判。
    now = preview(client, trip, departure="now", return_date=second, duration="half_day")
    assert now["days"][0]["window"] == {"start": "15:15", "end": "19:15"}
    assert request(client, trip, "card/preview", {"inputs": now["inputs"]})["card_id"] == now["card_id"]


def test_first_day_start_keeps_each_days_own_end(client, arrange):
    trip, _ = arrange
    second, third = (str(DAY + timedelta(days=offset)) for offset in (1, 2))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": third}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "17:00"},
                                                              second: {"start": "09:00", "end": "20:00"},
                                                              third: {"start": "09:00", "end": "16:00"}}})])
    card = preview(client, trip, date=str(DAY), return_date=third)
    arrived = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [
        {"start": "14:00", "end": "17:00"}, {"start": "09:00", "end": "20:00"}, {"start": "09:00", "end": "16:00"}]
    # 第 2 天起各天结束不同时，自选改开始时页面不带结束：每天的结束各自不变。
    later = request(client, trip, "card/preview", {"base_inputs": arrived["inputs"],
                                                   "inputs": {"start": "10:00", "duration": "custom", "day_ends": {str(DAY): "17:00"}}})
    assert [row["window"] for row in later["days"]] == [
        {"start": "14:00", "end": "17:00"}, {"start": "10:00", "end": "20:00"}, {"start": "10:00", "end": "16:00"}]


def test_first_day_start_keeps_an_end_said_for_that_day(client, arrange):
    trip, _ = arrange
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "18:00"}}})])
    # 对话里明说第一天 16:00 结束，再在卡上改第一天几点开始：仍按说的 16:00 结束，生成时和预览一致。
    said = preview(client, trip, date=str(DAY), time_date=str(DAY), end="16:00")
    assert said["days"][0]["window"] == {"start": "09:00", "end": "16:00"}
    arrived = request(client, trip, "card/preview", {"base_inputs": said["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [{"start": "14:00", "end": "16:00"}, {"start": "09:00", "end": "21:30"}]
    again = request(client, trip, "card/preview", {"inputs": arrived["inputs"]})
    assert again["card_id"] == arrived["card_id"]


def test_a_day_said_in_chat_keeps_its_own_time_when_every_day_is_changed_on_the_card(client, arrange):
    trip, _ = arrange
    second, third = (str(DAY + timedelta(days=offset)) for offset in (1, 2))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": third})])
    # 对话里说第 2 天 16:00 结束；卡上再定第一天 14:00 开始、改“第 2 天起几点开始”为 10:00（页面带上第一天和第 2 天现在的结束）。
    said = preview(client, trip, date=second, time_date=second, end="16:00", duration="custom")
    arrived = request(client, trip, "card/preview", {"base_inputs": said["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [
        {"start": "14:00", "end": "21:30"}, {"start": "09:00", "end": "16:00"}, {"start": "09:00", "end": "21:30"}]
    later = request(client, trip, "card/preview", {"base_inputs": arrived["inputs"], "inputs": {
        "start": "10:00", "duration": "custom", "day_ends": {str(DAY): "21:30", second: "16:00"}}})
    assert [row["window"] for row in later["days"]] == [
        {"start": "14:00", "end": "21:30"}, {"start": "10:00", "end": "16:00"}, {"start": "10:00", "end": "21:30"}]
    assert request(client, trip, "card/preview", {"inputs": later["inputs"]})["card_id"] == later["card_id"]
    # 再改每天的结束：第 2 天也跟着改。
    ended = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {
        "end": "20:00", "duration": "custom", "day_ends": {str(DAY): "21:30"}}})
    assert [row["window"]["end"] for row in ended["days"]] == ["21:30", "20:00", "20:00"]
    # 返程缩短到第 1 天：第 2 天保留的 16:00 作废，再延长回来不恢复。
    shorter = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {"return_date": str(DAY)}})
    longer = request(client, trip, "card/preview", {"base_inputs": shorter["inputs"], "inputs": {"return_date": third}})
    assert [row["window"]["end"] for row in longer["days"]][1:] == ["21:30", "21:30"]
    # 出发往后挪一天：第 2 天还在行程里，保留的 16:00 照旧。
    shifted = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {
        "date": second, "return_date": str(DAY + timedelta(days=3))}})
    assert shifted["inputs"]["day_ends"] == {second: "16:00"} and shifted["days"][0]["window"]["end"] == "16:00"
    # 改成现在出发：单独保留的时间都不再用，开始按此刻算。
    now = request(client, trip, "card/preview", {"base_inputs": later["inputs"], "inputs": {"departure": "now"}})
    assert "day_starts" not in now["inputs"] and "day_ends" not in now["inputs"]
    # 对话里说第 2 天 13:00 开始，卡上改每天几点结束（页面带上第 2 天的开始）：13:00 只管第 2 天，不铺到每一天。
    started = preview(client, trip, date=second, time_date=second, start="13:00", duration="custom")
    assert [row["window"]["start"] for row in started["days"]] == ["09:00", "13:00", "09:00"]
    for kept, starts in (({"day_starts": {second: "13:00"}}, ["09:00", "13:00", "09:00"]), ({}, ["09:00", "09:00", "09:00"])):
        ended = request(client, trip, "card/preview", {"base_inputs": started["inputs"], "inputs": {
            "end": "19:00", "duration": "custom", **kept}})
        assert [row["window"] for row in ended["days"]] == [{"start": start, "end": "19:00"} for start in starts]
        assert request(client, trip, "card/preview", {"inputs": ended["inputs"]})["card_id"] == ended["card_id"]


def test_shortening_to_one_day_ignores_an_end_kept_for_a_day_moved_out():
    from bianliang.arrange.inputs import Preview

    first, second = str(DAY), str(DAY + timedelta(days=1))
    base = {"date": first, "return_date": second, "start": "09:00", "duration": "half_day", "day_ends": {second: "18:00"}}
    # 记着结束的第 2 天移出了行程：留下的那天照旧按半天算。
    moved = Preview.model_validate({"base_inputs": base, "inputs": {"return_date": first}}).merged()
    assert moved.duration == "half_day" and moved.day_ends == {}
    # 留下的那天自己记着结束：按这个结束算。
    kept = Preview.model_validate({"base_inputs": {**base, "day_ends": {first: "18:00"}}, "inputs": {"return_date": first}}).merged()
    assert kept.duration == "custom" and kept.day_ends == {DAY: "18:00"}


def test_single_day_departure_keeps_an_explicit_end(client, arrange):
    trip, _ = arrange
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": str(DAY)}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "18:00"}}})])
    card = preview(client, trip, date=str(DAY), depart_at="14:00", end="16:00", duration="custom")
    assert card["days"][0]["window"] == {"start": "14:00", "end": "16:00"}
    again = request(client, trip, "card/preview", {"inputs": card["inputs"]})
    assert again["card_id"] == card["card_id"] and again["days"][0]["window"] == card["days"][0]["window"]


def test_chat_day_free_day_and_cleared_dates(client, arrange):
    trip, _ = arrange
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second}),
                         change("day_windows", {"default": {"start": "09:00", "end": "21:30"},
                                                "overrides": {str(DAY): {"start": "09:00", "end": "12:00"}}})])
    # 对话里说“第二天下午半天”：只改第二天的时间，第一天已填的 09:00–12:00 不动；改别的条件也照旧。
    card = preview(client, trip, date=second, start="13:00", duration="half_day")
    assert [row["window"] for row in card["days"]] == [{"start": "09:00", "end": "12:00"}, {"start": "13:00", "end": "17:00"}]
    assert card["inputs"]["time_date"] == second
    again = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"party_size": 2}})
    assert [row["window"] for row in again["days"]] == [row["window"] for row in card["days"]]
    # 只改返程日期：仍只管第二天；第二天移出日期范围时，那天的时间一起作废。
    third = str(DAY + timedelta(days=2))
    longer = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"return_date": third}})
    assert [row["window"] for row in longer["days"]] == [
        {"start": "09:00", "end": "12:00"}, {"start": "13:00", "end": "17:00"}, {"start": "09:00", "end": "21:30"}]
    shorter = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"return_date": str(DAY)}})
    assert [row["window"] for row in shorter["days"]] == [{"start": "09:00", "end": "12:00"}]
    assert not {"time_date", "start", "duration"} & set(shorter["inputs"])
    # 卡片上改“每天几点开始”就管每一天。
    every = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"start": "10:00"}})
    assert [row["window"]["start"] for row in every["days"]] == ["10:00", "10:00"] and "time_date" not in every["inputs"]
    # 留作自由活动的那天不推荐地点，也不写进分日安排。
    patch(client, trip, [change("free_days", [second], strength="soft")])
    free = preview(client, trip, date=str(DAY), return_date=second, duration="day")
    assert free["days"][1]["recommendation"] is None and free["days"][1]["note"] == "这天留作自由活动，不推荐地点。"
    assigned = free["adoption_preview"]["conditions"].get("day_assignments", {}).get("value", {})
    assert second not in assigned.values()
    # 清空日期时分日安排留着，等日期补齐再核对。
    patch(client, trip, [change("day_assignments", {PARK: second})])
    patch(client, trip, [change("dates", None, state="unset")])
    assert requirements(client, trip)["fields"]["day_assignments"]["value"] == {PARK: second}


def test_now_round_cap_evening_and_closed_day(client, db_session, arrange):
    trip, _ = arrange
    # 没说玩多久按全天：从现在玩到 21:30。
    assert request(client, trip, "card")["days"][0]["window"] == {"start": "15:15", "end": "21:30"}
    app.dependency_overrides[api.local_now] = lambda: at("21:40")
    night = preview(client, trip, departure="now", duration="half_day")
    assert night["days"][0]["window"] == {"start": "21:45", "end": "23:00"} and any("截到" in note for note in night["notes"])
    evening = preview(client, trip, date=str(DAY), start="17:30", end="19:30")
    assert evening["days"][0]["recommendation"]["set_id"] == "night"
    db_session.get(OpeningRule, f"open:night:{DAY}").business_status = "closed"
    closed = preview(client, trip, date=str(DAY), start="17:30", end="19:30")
    assert closed["days"][0]["recommendation"] is None and closed["days"][0]["rejected_sets"]["night"] == "closed"
    assert closed["days"][0]["note"].startswith("这段时间排不下合适的地点") and not closed["can_submit"]


def test_focus_no_session_and_partial_windows(client, arrange):
    trip, _ = arrange
    card = preview(client, trip, date=str(DAY), duration="half_day", focus="show")
    assert card["days"][0]["recommendation"]["set_id"] == "stage"
    assert preview(client, trip, date=str(DAY), duration="half_day", focus="food")["days"][0]["recommendation"]["set_id"] == "food"
    for edit, expected in [({"start": "10:00"}, {"start": "10:00", "end": "14:00"}),
                           ({"end": "12:30"}, {"start": "09:00", "end": "12:30"})]:
        revised = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": edit})
        assert revised["days"][0]["window"] == expected
    missed = preview(client, trip, date=str(DAY), start="12:00", end="16:00", set_id="stage")
    # 钉住的组合排不下了就换下一组。
    assert missed["days"][0]["recommendation"]["set_id"] != "stage" and missed["days"][0]["rejected_sets"]["stage"] == "no_session"


def test_missing_route_and_atomic_job_failure(client, db_session, arrange, monkeypatch):
    trip, provider = arrange
    provider.estimates[PARK, "place:b"] = Gap("fixture_missing")
    missing = preview(client, trip, date=str(DAY), set_id="short")
    assert missing["days"][0]["recommendation"]["set_id"] != "short" and missing["days"][0]["rejected_sets"]["short"] == "missing_route"
    provider.estimates.clear()
    card = preview(client, trip, date=str(DAY), set_id="short")
    def fail(*args, **kwargs):
        raise JobError(409, "planning_job_active")
    monkeypatch.setattr(api.jobs, "create_job", fail)
    request(client, trip, "submit", submission(card), status=409)
    assert counts(db_session) == (0, 0, 0, 0, 0)
    for action, body in [("card", None), ("card/preview", {}), ("alternatives", {"item_id": PARK, "date": str(DAY)}), ("submit", submission(card))]:
        request(client, trip, action, body, status=404, headers={"X-BL-Owner": "other"})


def test_curated_catalog_coverage():
    classes = Counter(row.duration_class for row in STARTERS)
    assert set(classes) == {"2h", "half_day", "day"} and min(classes.values()) >= 3
    assert sum(row.time_of_day == "evening" for row in STARTERS) >= 2
    assert sum("show" in row.tags and any(item.item_id.startswith("program:") for item in row.items) for row in STARTERS) >= 2
    assert sum("food" in row.tags and any(item.group == "eat" for item in row.items) for row in STARTERS) >= 3
    assert len({row.set_id for row in STARTERS}) == len(STARTERS)


def test_multiday_recommends_one_set_per_day_and_anchors_departure(client, arrange):
    trip, _ = arrange
    tomorrow = str(DAY + timedelta(days=1))
    card = preview(client, trip, date=str(DAY), return_date=tomorrow)
    assert card["dates"] == {"start_date": str(DAY), "end_date": tomorrow}
    assert [row["window"] for row in card["days"]] == [{"start": "09:00", "end": "21:30"}] * 2
    sets = [row["recommendation"] for row in card["days"]]
    assert all(sets) and sets[0]["set_id"] != sets[1]["set_id"]
    items = [[item["item_id"] for item in offer["items"]] for offer in sets]
    assert not set(items[0]) & set(items[1])
    assert card["adoption_preview"]["conditions"]["day_assignments"]["value"] == {
        **{item: str(DAY) for item in items[0]}, **{item: tomorrow for item in items[1]}}
    # 赶时间回去只管返程那天。
    returning = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"arrive_by": "18:00", "end_point": STATION}})
    assert [row["window"]["end"] for row in returning["days"]] == ["21:30", "18:00"]
    # 第一天到得晚：只改第一天的开始，第 2 天照旧；采用后存成第一天单独的时间。
    arrived = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"depart_at": "14:00"}})
    assert [row["window"] for row in arrived["days"]] == [{"start": "14:00", "end": "21:30"}, {"start": "09:00", "end": "21:30"}]
    assert arrived["adoption_preview"]["conditions"]["day_windows"]["value"]["overrides"][str(DAY)] == {"start": "14:00", "end": "21:30"}
    # 换掉第一天的一个地点：不能换成第二天推荐的地点，第二天不变。
    target = items[0][1]
    options = request(client, trip, "alternatives", {"inputs": card["inputs"], "item_id": target, "date": str(DAY)})["alternatives"]
    assert options and not {row["item_id"] for row in options} & set(items[1])
    swapped = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {
        "picks": {str(DAY): {"set_id": options[0]["set_id"], "replacements": options[0]["replacements"]}}}})
    assert swapped["days"][1]["recommendation"]["items"] == card["days"][1]["recommendation"]["items"]
    assert swapped["days"][0]["recommendation"]["items"][1]["item_id"] == options[0]["item_id"]
    result = request(client, trip, "submit", submission(swapped))
    assert len(result["added_items"]) == len(items[0]) + len(items[1])
    assigned = requirements(client, trip)["fields"]["day_assignments"]["value"]
    assert assigned[options[0]["item_id"]] == str(DAY) and all(assigned[item] == tomorrow for item in items[1])


def test_multiday_now_departure_and_limits(client, arrange):
    trip, _ = arrange
    tomorrow = DAY + timedelta(days=1)
    now = preview(client, trip, departure="now", return_date=str(tomorrow), duration="half_day")
    assert [row["window"] for row in now["days"]] == [{"start": "15:15", "end": "19:15"}, {"start": "09:00", "end": "13:00"}]
    assert now["inputs"]["depart_at"] == "15:15" and now["inputs"]["departure"] == "specified"
    app.dependency_overrides[api.local_now] = lambda: at("08:15", tomorrow)
    edited = request(client, trip, "card/preview", {"base_inputs": now["inputs"], "inputs": {"party_size": 3}})
    assert edited["dates"] == now["dates"] and edited["days"][0]["window"] == now["days"][0]["window"]
    # 改“第 2 天起几点开始”不动首日的出发时间。
    later = request(client, trip, "card/preview", {"base_inputs": now["inputs"], "inputs": {"start": "10:00"}})
    assert [row["window"]["start"] for row in later["days"]] == ["15:15", "10:00"]
    assert later["inputs"]["depart_at"] == "15:15"
    # 晚上现在出发、没说玩多久：第一天按全天至少玩 2 小时（截到 23:00），不沿用默认的 21:30。
    app.dependency_overrides[api.local_now] = lambda: at("21:07")
    late = preview(client, trip, departure="now", return_date=str(tomorrow))
    assert [row["window"] for row in late["days"]] == [{"start": "21:15", "end": "23:00"}, {"start": "09:00", "end": "21:30"}]
    assert any("截到" in note for note in late["notes"])
    ready = request(client, trip, "card/preview", {"base_inputs": late["inputs"], "inputs": {"party_size": 2}})
    assert ready["days"][0]["window"] == {"start": "21:15", "end": "23:00"}
    for return_date, code in [(DAY + timedelta(days=3), "arrange_trip_too_long"), (DAY - timedelta(days=1), "arrange_return_before_departure")]:
        body = {"inputs": {"date": str(DAY), "return_date": str(return_date)}}
        assert request(client, trip, "card/preview", body, status=422)["detail"] == code


def test_first_replacement_keeps_open_endpoints_and_rechecks_on_time_edit(client, arrange):
    trip, _ = arrange
    changed = preview(client, trip, date=str(DAY), duration="half_day", set_id="three", replacements={PARK: "place:d"})
    assert changed["start_point"] is changed["end_point"] is None
    assert changed["days"][0]["recommendation"]["items"][0]["item_id"] == "place:d"
    evening = request(client, trip, "card/preview", {"base_inputs": changed["inputs"], "inputs": {"start": "17:30", "end": "19:30"}})
    assert evening["days"][0]["recommendation"]["set_id"] == "night" and evening["start_point"] is evening["end_point"] is None
    assert [item["item_id"] for item in request(client, trip, "submit", submission(evening))["added_items"]] == ["place:night"]


def test_pending_removal_and_demotion_confirmed_together(client, db_session, arrange):
    trip, _ = arrange
    trip = put_item(client, put_item(client, trip, PARK, priority="must"), "place:b")
    confirm(client, trip)
    trip = put_item(client, trip, PARK, priority="want", rank=1)
    assert client.delete(f"/api/v2/trips/{trip['trip_id']}/basket/items/place:b", headers=OWNER,
                         params={"expected_revision": trip["basket_revision"]}).status_code == 200
    card = preview(client, trip, date=str(DAY), duration="half_day")
    assert {row["action"] for row in card["adoption_preview"]["confirm_changes"]} == {"update", "remove"}
    result = request(client, trip, "submit", submission(card))
    assert not {"place:b", PARK}.intersection(item["item_id"] for item in result["added_items"])
    after = read_trip(client, trip)
    assert after["needs_interest_confirmation"] is False
    manual = after["basket"]["play"]["want"][0]
    assert (manual["item_id"], manual["rank"], manual["source"]) == (PARK, 1, "user")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.scalar(select(BasketItem).where(BasketItem.item_id == PARK)).source = "unknown"
        db_session.flush()


def test_guest_cookie_csrf_and_readonly_identity(client, db_session, arrange, monkeypatch):
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "0")
    csrf = {"X-BL-CSRF": "1"}
    guest_trip = create_trip(client, headers=csrf)
    before = db_session.scalar(select(GuestIdentity.last_used_at))
    card = request(client, guest_trip, "card", headers={})
    for action, body in [("card/preview", {}), ("alternatives", {"item_id": PARK, "date": str(DAY)}), ("submit", submission(card))]:
        assert request(client, guest_trip, action, body, status=403, headers={})["detail"] == "csrf_failed"
    assert request(client, guest_trip, "card/preview", {}, status=403, headers={**csrf, "Origin": "https://other.example"})["detail"] == "csrf_failed"
    request(client, guest_trip, "card/preview", {}, headers=csrf)
    assert db_session.scalar(select(GuestIdentity.last_used_at)) == before
    assert request(client, arrange[0], "card", status=404, headers={})["detail"] == "trip_not_found"


def test_changed_dates_require_explicit_meal_adoption(client, arrange):
    trip, _ = arrange
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": str(DAY)}),
                         change("meal_authorizations", {"meals": [{"date": str(DAY), "meal": "lunch", "required": True}]})])
    card = preview(client, trip, date=str(DAY + timedelta(days=1)))
    suggestion = next(row["suggestion"]["value"] for row in card["pending_fields"] if row["field"] == "meal_authorizations")
    assert suggestion == {"meals": [], "snack_substitutions": []} and not card["can_submit"]
    updated = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"meal_authorizations": suggestion}})
    request(client, trip, "submit", submission(updated))
    assert requirements(client, trip)["fields"]["meal_authorizations"]["value"] == suggestion


def test_in_park_moves_follow_the_planner_instead_of_routing(client, db_session):
    # 舞台在园内另一处、查不到园内路线：与主引擎一致，园内不查路线，项目之间按每次换场时间。
    catalog = PlanningCatalog(db_session)
    catalog.place("qmg", "scenic").suggested_stay_min = 20
    catalog.opening("qmg", "08:00", "19:00", last="17:00")
    catalog.place("stage_east", "poi", parent="qmg", catalog=False)
    catalog.place("stage_west", "poi", parent="qmg", catalog=False)
    catalog.program("east", "stage_east", "10:10", "10:40")
    catalog.program("west", "stage_west", "11:00", "11:30")
    db_session.flush()
    trip = create_trip(client)
    provider = FixtureTransferProvider()  # 任何一段路线都查不到
    sets = [group("inner", "half_day", [PARK, "program:east", "program:west"], "show")]
    app.dependency_overrides.update({starter_sets: lambda: sets, api.local_now: lambda: at("08:30"),
                                    api.travel_source: lambda: lambda start, public_points: provider})
    try:
        card = preview(client, trip, date=str(DAY), start="09:00", duration="half_day", set_id="inner")
    finally:
        for key in (starter_sets, api.local_now, api.travel_source):
            app.dependency_overrides.pop(key, None)
    assert card["days"][0]["recommendation"] and card["days"][0]["recommendation"]["set_id"] == "inner", (card["days"][0]["rejected_sets"], card["notes"])
    assert provider.calls == []


def test_route_lookups_treat_only_station_poi_endpoints_as_public(client, arrange):
    trip, provider = arrange
    seen = []
    app.dependency_overrides[api.travel_source] = lambda: lambda start, public_points: seen.append(public_points) or provider
    north = {"label": "开封北站", "lon": 114.261641, "lat": 34.839203, "coordinate_system": "gcj02",
             "source": "amap_poi", "poi_id": "B017A0N31O"}
    city = {"label": "开封站", "lon": 114.354785, "lat": 34.771811, "coordinate_system": "gcj02", "source": "map_pick"}
    card = preview(client, trip, date=str(DAY), duration="half_day", start_point=north, end_point=city)
    assert card["start_point"]["poi_id"] == "B017A0N31O" and card["end_point"]["source"] == "map_pick"
    assert seen == [frozenset({(114.261641, 34.839203)})]
    # Ending at a map pick on exactly the station's point: planning sees one location there, so nothing is shared.
    seen.clear()
    preview(client, trip, date=str(DAY), duration="half_day", start_point=north,
            end_point={**city, "lon": north["lon"], "lat": north["lat"]})
    assert seen == [frozenset()]


def test_station_points_cover_the_whole_trip_like_in_planning(client, arrange):
    trip, provider = arrange
    seen = []
    app.dependency_overrides[api.travel_source] = lambda: lambda start, public_points: seen.append(public_points) or provider
    north = {"label": "开封北站", "lon": 114.261641, "lat": 34.839203, "coordinate_system": "gcj02",
             "source": "amap_poi", "poi_id": "B017A0N31O"}
    second = str(DAY + timedelta(days=1))
    patch(client, trip, [change("dates", {"start_date": str(DAY), "end_date": second})])

    def stay(place, revision):
        hotel = client.put(f"/api/v2/trips/{trip['trip_id']}/overnights/{DAY}", headers=OWNER, json={
            "expected_lodging_revision": revision, "kind": "custom_location", "place": place, "provenance": {"channel": "card"}})
        assert hotel.status_code == 200, hotel.text

    stay(north, 0)  # Staying at the station POI counts like a start or end.
    preview(client, trip, date=str(DAY), return_date=second, start_point=STATION, end_point=STATION)
    assert seen == [frozenset({(114.261641, 34.839203)})] * 2
    # Day 2 ends at a map pick on the station's point: planning checks the whole trip, so day 1 shares nothing either.
    seen.clear()
    stay({"place_id": "cafe", "label": "旅馆", "coordinate_system": "unknown"}, 1)
    preview(client, trip, date=str(DAY), return_date=second, start_point=north,
            end_point={**north, "source": "map_pick", "poi_id": None, "label": "地图选点"})
    assert seen == [frozenset()] * 2


def test_next_set_skips_seen_sets_until_none_left_and_resets_on_new_window(client, arrange):
    trip, _ = arrange
    card = preview(client, trip, date=str(DAY), duration="half_day")
    first = card["days"][0]["recommendation"]["set_id"]
    seen = [first]
    while True:
        card = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"picks": {str(DAY): {"skip_sets": seen}}}})
        if not card["days"][0]["recommendation"]:
            break
        assert card["days"][0]["recommendation"]["set_id"] not in seen
        seen.append(card["days"][0]["recommendation"]["set_id"])
    assert len(seen) >= 2
    assert card["days"][0]["note"] == "这个时段能排下的组合都看过了，可以从头再看，或换日期、延长时间。"
    # 换时间后从头推荐，不再带着跳过列表。
    fresh = request(client, trip, "card/preview", {"base_inputs": card["inputs"], "inputs": {"start": "10:00"}})
    assert fresh["inputs"]["picks"][str(DAY)]["skip_sets"] == []
    assert fresh["days"][0]["recommendation"]


def test_sets_are_offered_only_in_windows_at_least_their_duration_class(client, arrange):
    # 半天的组合不硬塞进两小时（全天同理）：会挤掉正餐或休息，主干会删项。
    trip, _ = arrange
    short = preview(client, trip, date=str(DAY), start="09:00", duration="2h")
    assert short["days"][0]["recommendation"]["set_id"] == "short"
    for key in ("three", "stage", "food"):
        assert short["days"][0]["rejected_sets"].get(key, "set_longer_than_window") == "set_longer_than_window"
    picked = preview(client, trip, date=str(DAY), start="09:00", duration="2h", set_id="three")
    assert picked["days"][0]["recommendation"]["set_id"] == "short" and picked["days"][0]["rejected_sets"]["three"] == "set_longer_than_window"
    half = preview(client, trip, date=str(DAY), start="09:00", duration="half_day")
    assert half["days"][0]["recommendation"]["set_id"] == "three"


def test_sets_follow_their_time_of_day(client, arrange):
    # 白天的组合不进傍晚开始的时段（会挤掉晚饭），晚上的组合不进白天就结束的时段。
    trip, _ = arrange
    evening = preview(client, trip, date=str(DAY), start="17:30", duration="2h")
    assert evening["days"][0]["recommendation"]["set_id"] == "night"
    assert preview(client, trip, date=str(DAY), start="17:30", duration="2h", set_id="short")["days"][0]["rejected_sets"] == {
        "short": "set_outside_time_of_day"}
    assert preview(client, trip, date=str(DAY), start="09:00", duration="2h", set_id="night")["days"][0]["rejected_sets"] == {
        "night": "set_outside_time_of_day"}
