from copy import deepcopy
from datetime import date
from uuid import UUID

import pytest
from sqlalchemy import select

from bianliang.content.models import CatalogItem, Place
from bianliang.jobs.models import PlanningJob
from bianliang.planning.replan import changed_stays, check_preserved, diff
from bianliang.planner.contract import Activity
from bianliang.planning.timing_notices import earliest_visit_end, timing_tradeoffs
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.requirements.service import ask_question, current_document
from bianliang.workflow.models import ChangeProposal
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.assistant_helpers import interest, req, search_catalog, send
from tests.itinerary_helpers import confirm as confirm_itinerary, lifecycle
from tests.planning_helpers import at, document, worker
from tests.test_lodging import lodging_body
from tests.test_replan_s10 import formal, job_result, replan, saved_candidate
from tests.test_workspace import OWNER, create_trip, put_item, confirm

FIRST, SECOND = date(2026, 11, 19), date(2026, 11, 20)
SPAN = {"start_date": str(FIRST), "end_date": str(SECOND)}
WINDOWS = {"default": {"start": "09:00", "end": "22:00"},
           "overrides": {str(SECOND): {"start": "10:00", "end": "22:00"}}}
SECOND_EVENING = {"quote": "第二天晚上", "date_quote": "第二天", "period": "晚上"}


@pytest.fixture
def confirmed_trip(monkeypatch, planning_catalog, planning_sessions):
    monkeypatch.setattr("tests.test_replan_s10.DAY", FIRST)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("09:00", date(2026, 11, 18)))
    with planning_sessions.begin() as session:
        catalog = type(planning_catalog)(session)
        for identity, day, name in (("park", FIRST, "开封府"), ("otherpark", SECOND, "清园"), ("end", SECOND, "龙亭")):
            catalog.opening(identity, day=day)
            session.get(CatalogItem, f"place:{identity}").title = name
        catalog.opening("restaurant1", day=FIRST)
        catalog.place("night-market", "night_market")
        catalog.opening("night-market", "09:00", "22:00", day=SECOND)
        session.get(CatalogItem, "place:night-market").title = "鼓楼夜市"
    selections = [("place:park", "must"), ("vendor:vendor1", "must"), ("place:otherpark", "must"), ("place:end", "want")]
    return formal(planning_sessions, selections, document(dates=SPAN, day_windows={**WINDOWS, "overrides": {}},
        visit_durations={"place:park": {"minutes": 120}, "place:otherpark": {"minutes": 90},
                         "place:end": {"minutes": 45}, "vendor:vendor1": {"minutes": 45}},
        day_assignments={"place:park": str(FIRST), "vendor:vendor1": str(FIRST),
                         "place:otherpark": str(SECOND), "place:end": str(SECOND)}), nights=1)


def queued(sessions, identity, dates):
    with sessions() as session:
        job = session.get(PlanningJob, UUID(str(identity)))
        assert job.kind == "replan" and job.scope["dates"] == [str(day) for day in dates]
        return job


def departure(client, trip_id):
    return send(client, {"intents": [{"kind": "requirement_update"}],
                         "requirement_changes": [req("day_windows", WINDOWS, "十点再出发")]},
                text="第二天我们想十点再出发", trip=trip_id)[0]


def test_existing_interest_timing_queues_adjustment_of_confirmed_trip(client, planning_sessions, confirmed_trip):
    old, version = confirmed_trip
    text = "第二天晚上去清园"
    response, _ = send(client, {"intents": [{"kind": "interest_change"}],
        "interest_changes": [interest("add", "place:otherpark", text, priority=None, timing=SECOND_EVENING)]},
        text=text, trip=old.trip_id)
    saved, adjustment = response["applied"]
    assert saved["priority"] == "must" and saved["timing"] == {
        "date": str(SECOND), "date_label": "第二天", "start": "18:00", "end": "22:00", "time_label": "晚上"}
    assert adjustment["kind"] == "adjustment" and adjustment["job_id"] == response["job"]["job_id"]
    queued(planning_sessions, adjustment["job_id"], [SECOND])
    assert response["itinerary_version_id"] == str(version.itinerary_version_id)
    assert "已记下：「清园」安排在第二天晚上（18:00–22:00），排方案时会尽量照办" in response["display_text"]


def test_spoken_walking_limit_queues_adjustment_of_confirmed_trip(client, planning_sessions, confirmed_trip):
    old, version = confirmed_trip
    text = "每天最多走3公里"
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 3}, text, strength="hard")]},
                       text=text, trip=old.trip_id)
    saved, adjustment = response["applied"]
    assert saved["field"] == "walking_limit" and adjustment["kind"] == "adjustment"
    queued(planning_sessions, adjustment["job_id"], [FIRST, SECOND])
    assert response["itinerary_version_id"] == str(version.itinerary_version_id)


def test_second_day_auto_replan_and_explicit_retry_keep_scope(client, planning_sessions, confirmed_trip):
    old, version = confirmed_trip
    response = departure(client, old.trip_id)
    job = queued(planning_sessions, response["job"]["job_id"], [SECOND])
    assert any(row["kind"] == "next_step" and "11-20" in row["text"] for row in response["outcome_lines"])
    assert all(row["kind"] != "confirmation_required" for row in response["outcome_lines"])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    assert candidate.days[0] == version.content["days"][0]
    assert candidate.diff["unchanged_dates"] == [str(FIRST)]
    assert candidate.diff["time_changed"]
    requested, _ = send(client, {"intents": [{"kind": "planning_request"}], "planning_request": True},
                        trip=old.trip_id, text="按刚才这些改动，帮我重新安排一下")
    queued(planning_sessions, requested["job"]["job_id"], [SECOND])
    assert requested["itinerary_version_id"] == str(version.itinerary_version_id)
    agreed, _ = send(client, {"intents": [{"kind": "smalltalk"}]}, text="好的就这样", trip=old.trip_id)
    assert any(row["kind"] == "confirmation_required" for row in agreed["outcome_lines"])


def test_walking_and_taxi_are_global_and_replace_queued_work(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    first = departure(client, old.trip_id)
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "每天走两公里左右", strength="soft"),
                                                          req("transport_modes", ["taxi"], "多打车")]},
                       text="每天走两公里左右，多打车", trip=old.trip_id)
    queued(planning_sessions, response["job"]["job_id"], [FIRST, SECOND])
    assert any("影响全部剩余日期" in row["text"] for row in response["outcome_lines"])
    with planning_sessions() as session:
        assert session.get(PlanningJob, UUID(first["job"]["job_id"])).status == "invalidated"


def test_soft_walking_limit_changes_equal_time_route_on_automatic_replan(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 1}, "每天走一公里左右", strength="soft")]},
                       text="每天走一公里左右", trip=old.trip_id)
    job = queued(planning_sessions, response["job"]["job_id"], [FIRST, SECOND])
    assert not job.scope.get("walking")

    class WalkingFixture(FixtureTransferProvider):
        def estimate(self, origin, destination, modes, day):
            short = (origin.loc_id, destination.loc_id) in {("place:start", "place:restaurant1"),
                                                           ("place:restaurant1", "place:park"),
                                                           ("place:park", "place:start")}
            return Estimate(5, "walk", {"kind": "fixture", "walking_m": 100 if short else 800})

    assert worker(planning_sessions, provider=WalkingFixture()).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    first_day = candidate.days[0]
    assert [row["item_id"] for row in first_day["activities"]] == ["vendor:vendor1", "place:park"]
    assert sum(leg["estimate"]["walking_m"] for leg in first_day["transfers"]) == 300


def test_free_day_structured_write_requires_quote(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    changes = {"requirement_changes": [req("free_days", [str(SECOND)], "第二天自由活动")]}
    send(client, changes, text="你好", trip=old.trip_id)
    with planning_sessions() as session:
        assert current_document(session, session.get(Trip, old.trip_id))["free_days"]["state"] == "unset"


@pytest.mark.parametrize("scenario", ["moves", "conflict", "started", "cancel_pending"])
def test_declaring_second_day_free_replans_unstarted_days(client, planning_sessions, planning_catalog, monkeypatch, scenario):
    first, second = date(2026, 11, 20), date(2026, 11, 21)
    monkeypatch.setattr("tests.test_replan_s10.DAY", first)
    now = at("13:00", first) if scenario == "started" else at("08:00", first)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: now)
    targets = {"place:park", "vendor:vendor1", "place:end"}
    with planning_sessions.begin() as session:
        catalog = type(planning_catalog)(session)
        catalog.opening("otherpark", start="09:00", day=first)
        for identity, item, title in (("park", "place:park", "开封府"), ("restaurant1", "vendor:vendor1", "第一楼"),
                                      ("end", "place:end", "龙亭")):
            catalog.opening(identity, day=second)
            session.get(CatalogItem, item).title = title
    old, version = formal(planning_sessions, [(item, "must") for item in sorted(targets | {"place:otherpark"})],
        document(dates={"start_date": str(first), "end_date": str(second)},
                 day_windows={"default": {"start": "09:00", "end": "20:00"}, "overrides": {}},
                 visit_durations={"place:park": {"minutes": 120}, "vendor:vendor1": {"minutes": 45},
                                  "place:end": {"minutes": 90}, "place:otherpark": {"minutes": 600 if scenario == "conflict" else 90}}),
        nights=1)
    assert {row["item_id"] for row in version.content["days"][1]["activities"]} == targets
    with planning_sessions.begin() as session:
        catalog = type(planning_catalog)(session)
        for identity in ("park", "restaurant1", "end"):
            catalog.opening(identity, day=first)

    text = "第二天我们想自由活动，不安排景点了"
    model = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [req("free_days", [str(second)], text)]}
    if scenario == "moves":
        model["replan_request"] = {"day_refs": ["day:2"], "quote": text}
    response, _ = send(client, model, text=text, trip=old.trip_id)
    dates = [second] if scenario == "started" else [first, second]
    job = queued(planning_sessions, response["job"]["job_id"], dates)
    rendered_dates = "11-21" if scenario == "started" else "11-20、11-21"
    assert any(f"已把第二天设为自由活动，并重新安排 {rendered_dates}" in row["text"] for row in response["outcome_lines"])
    cancel = "第二天取消自由活动，重新安排"
    cancellation = {"requirement_changes": [req("free_days", [], cancel)]}
    if scenario == "cancel_pending":
        response, _ = send(client, cancellation, text=cancel, trip=old.trip_id)
        queued(planning_sessions, response["job"]["job_id"], [second])
        assert job_result(planning_sessions, job)["status"] == "invalidated"
        return
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    if scenario == "moves":
        candidate = saved_candidate(planning_sessions, job)
        assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
        assert {row["item_id"] for row in candidate.days[0]["activities"]} >= targets
        assert not any(row["item_id"] in targets for row in candidate.days[1]["activities"])
        confirm_itinerary(client, candidate, base=version.itinerary_version_id)
        response, _ = send(client, cancellation, text=cancel, trip=old.trip_id)
        queued(planning_sessions, response["job"]["job_id"], [second])
    else:
        assert job_result(planning_sessions, job)["business_result"] == "proven_conflict"
        with planning_sessions() as session:
            options = [row.payload for row in session.scalars(select(ChangeProposal).where(ChangeProposal.trip_id == old.trip_id))]
        assert any(row["adjustment"] == "cancel_free_day" for row in options)
        assert all(row.get("date") != str(second) for row in options if row["adjustment"] == "extend_window")
        moves = [row for row in options if row["adjustment"] == "move_to_other_day"]
        if scenario == "conflict":
            assert moves and all(row["date"] == str(first) and row["item_id"] in targets for row in moves)
        else:
            assert moves == []


def test_structured_replan_cannot_narrow_global_input_change(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    response, _ = send(client, {"requirement_changes": [req("transport_modes", ["taxi"], "多打车")],
                               "replan_request": {"day_refs": ["tomorrow"], "quote": "明天少走点路，多打车"}},
                       text="明天少走点路，多打车", trip=old.trip_id)
    queued(planning_sessions, response["job"]["job_id"], [FIRST, SECOND])
    assert any(row["kind"] == "next_step" and "影响全部剩余日期" in row["text"] for row in response["outcome_lines"])


def test_only_explicit_full_trip_replans_both_days(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    departure(client, old.trip_id)
    response, _ = send(client, {"planning_request": True}, text="整趟重新规划，换一套方案", trip=old.trip_id)
    job = queued(planning_sessions, response["job"]["job_id"], [FIRST, SECOND])
    assert job.scope["full_trip"] is True
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    assert saved_candidate(planning_sessions, job).diff["full_trip"] is True


def test_global_change_without_today_anchor_still_queues_tomorrow(client, planning_sessions, confirmed_trip, monkeypatch):
    old, _ = confirmed_trip
    lifecycle(client, old.trip_id, "start")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("13:00", FIRST))
    response, _ = send(client, {"requirement_changes": [req("transport_modes", ["taxi"], "多打车")]},
                       text="少走路，多打车", trip=old.trip_id)
    queued(planning_sessions, response["job"]["job_id"], [SECOND])
    assert any("你现在在哪里" in row["text"] for row in response["outcome_lines"])


def test_requirement_write_does_not_queue_a_draft(client):
    trip = create_trip(client)
    response = departure(client, trip["trip_id"])
    assert response["job"] is None
    assert all(row["kind"] != "adjustment" for row in response["applied"])


def test_lodging_adjustment_replans_both_sides_and_compares_fees(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    url = f"/api/v2/trips/{old.trip_id}/overnights/{FIRST}"
    body = lodging_body(revision=1, kind="user_booked",
                        quote={"amount_minor": 15000, "unit": "room_night", "known": True})
    response = client.put(url, headers=OWNER, json=body)
    assert response.status_code == 200, response.text
    receipt = response.json()["adjustment"]
    job = queued(planning_sessions, receipt["job_id"], [FIRST, SECOND])
    assert job.scope["overnight_nights"] == [str(FIRST)]
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable", job_result(planning_sessions, job)
    cost = candidate.diff["cost_change"]
    assert cost["after_known"] - cost["before_known"] == 5000
    response = client.put(url, headers=OWNER, json={**body, "expected_lodging_revision": 2})
    assert response.status_code == 200 and response.json()["lodging_revision"] == 2


def test_changed_stay_connects_the_rearranged_day_and_blocks_a_kept_day_that_cannot_reach_it(
        client, planning_sessions, confirmed_trip, monkeypatch):
    old, _ = confirmed_trip
    lifecycle(client, old.trip_id, "start")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("13:00", FIRST))
    body = lodging_body(revision=1, kind="user_booked", place={"place_id": "end", "label": "新酒店", "coordinate_system": "unknown"},
                        quote={"amount_minor": 15000, "unit": "room_night", "known": True})
    response = client.put(f"/api/v2/trips/{old.trip_id}/overnights/{FIRST}", headers=OWNER, json=body)
    assert response.status_code == 200, response.text
    # 今天在玩、没给现在位置，只重排明天；明天要从新酒店出发，今天没重排、收尾到不了新酒店，不能确认。
    job = queued(planning_sessions, response.json()["adjustment"]["job_id"], [SECOND])
    assert not job.scope.get("overnight_nights")
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    second = next(day for day in candidate.days if day["date"] == str(SECOND))
    assert second["start"]["place_id"] == "end", second["start"]
    assert candidate.status != "confirmable"
    assert {"code": "protected_day_lodging_mismatch", "date": str(FIRST)} in candidate.review["issues"]
    assert [row["amount_minor"] for row in candidate.costs["items"] if row.get("night") == str(FIRST)] == [15000]
    assert candidate.diff["cost_change"]["after_known"] != candidate.diff["cost_change"]["before_known"]
    # 游客给出现在的位置后两天一起重排：今天收尾到新酒店，住宿卡片和费用也是新酒店。
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: FIRST)
    job = replan(planning_sessions, old.trip_id, [str(FIRST), str(SECOND)], anchor="13:00", location={"place_id": "park"})
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable", job_result(planning_sessions, job)
    first = next(day for day in candidate.days if day["date"] == str(FIRST))
    assert first["end"]["place_id"] == first["overnight"]["place"]["place_id"] == "end"
    assert [row["amount_minor"] for row in candidate.costs["items"] if row.get("night") == str(FIRST)] == [15000]


def test_same_stay_rebooked_at_a_new_price_updates_the_kept_day_card_to_match_the_cost(
        client, planning_sessions, confirmed_trip, monkeypatch):
    old, _ = confirmed_trip
    lifecycle(client, old.trip_id, "start")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("13:00", FIRST))
    body = lodging_body(revision=1, kind="user_booked", quote={"amount_minor": 15000, "unit": "room_night", "known": True})
    response = client.put(f"/api/v2/trips/{old.trip_id}/overnights/{FIRST}", headers=OWNER, json=body)
    assert response.status_code == 200, response.text
    # 同一家酒店改成已预订、价格变了，只重排明天：今天照旧，住宿卡和费用都按现在的价格和预订状态。
    job = queued(planning_sessions, response.json()["adjustment"]["job_id"], [SECOND])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable", job_result(planning_sessions, job)
    first = next(day for day in candidate.days if day["date"] == str(FIRST))
    assert first["overnight"]["quote"]["amount_minor"] == 15000 and first["overnight"]["booking"] == "user_booked"
    assert [row["amount_minor"] for row in candidate.costs["items"] if row.get("night") == str(FIRST)] == [15000]


def test_renaming_the_same_stay_is_not_a_change_of_stay():
    context = {"base": {"day": {"date": str(FIRST), "activities": []}}, "base_preparation": {"overnights": [
        {"night_date": str(FIRST), "place": {"place_id": "start", "label": "酒店A"}, "quote": {"amount_minor": 100}},
        {"night_date": str(SECOND), "place": {"place_id": None, "label": "酒店B", "lon": 114.35, "lat": 34.8,
                                              "coordinate_system": "gcj02"}, "quote": {"amount_minor": 100}}]}}
    renamed = [{"night_date": str(FIRST), "place": {"place_id": "start", "label": "酒店A（已订）"}, "quote": {"amount_minor": 120}},
               {"night_date": str(SECOND), "place": {"place_id": None, "label": "酒店B 已订", "lon": 114.35, "lat": 34.8,
                                                     "coordinate_system": "gcj02"}, "quote": {"amount_minor": 100}}]
    assert changed_stays(context, renamed) == set()
    assert changed_stays(context, renamed, priced=True) == {str(FIRST)}
    moved = [{**renamed[1], "place": {**renamed[1]["place"], "lon": 114.36}}]
    assert changed_stays(context, moved) == {str(SECOND)}
    # 同一家只改成已预订：住处没换，但要重新计费、更新住宿卡。
    booked = [{**renamed[1], "booked": True}]
    assert changed_stays(context, booked) == set() and changed_stays(context, booked, priced=True) == {str(SECOND)}


def test_stays_are_compared_with_what_the_formal_itinerary_actually_used():
    # 旧版本只重排一天时，准备快照里记的是新住处，正式行程那天实际还写着原来的住处：以正式行程为准，仍算换了住处。
    place_a = {"place_id": "a", "label": "酒店A"}
    place_b = {"place_id": "b", "label": "酒店B"}
    context = {"base": {"days": [{"date": str(FIRST), "activities": [],
                                  "overnight": {"night_date": str(FIRST), "place": place_a, "quote": {"amount_minor": 100}}}]},
               "base_preparation": {"overnights": [{"night_date": str(FIRST), "place": place_b, "quote": {"amount_minor": 150}}]}}
    now = [{"night_date": str(FIRST), "place": place_b, "quote": {"amount_minor": 150}}]
    assert changed_stays(context, now) == {str(FIRST)} == changed_stays(context, now, priced=True)


def test_clear_timing_and_confirm_snapshot(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    trip = client.get(f"/api/v2/trips/{old.trip_id}", headers=OWNER).json()
    updated = put_item(client, trip, "place:end", expression={"timing": {"date": str(SECOND), "start": "18:00", "end": "22:00"},
        "timing_quote": "第二天晚上去龙亭", "quote_turn": "previous"})
    accepted = confirm(client, updated)
    original = queued(planning_sessions, accepted["trip"]["latest_adjustment"]["job_id"], [SECOND])
    updated = put_item(client, accepted["trip"], "place:end", expression={"quote_turn": "previous"})
    accepted = confirm(client, updated)
    assert next(row for row in accepted["snapshot"]["entries"] if row["item_id"] == "place:end")["expression"] == {}
    new = queued(planning_sessions, accepted["trip"]["latest_adjustment"]["job_id"], [SECOND])
    assert new.job_id != original.job_id


def test_unavailable_night_preference_does_not_conflict_with_must_visit(client, planning_catalog, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    with planning_sessions.begin() as session:
        catalog = type(planning_catalog)(session)
        catalog.place("early-market", "night_market")
        catalog.opening("early-market", "09:00", "17:00", day=SECOND)
        session.get(CatalogItem, "place:early-market").title = "早集"
    text = "第二天晚上一定要去早集"
    addition = {"interest_changes": [interest("add", "place:early-market", "一定要去早集", priority="must",
                                             timing=SECOND_EVENING)]}
    response, _ = send(client, script=[search_catalog("早集"), addition, addition], text=text, trip=old.trip_id)
    job = queued(planning_sessions, response["job"]["job_id"], [SECOND])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    assert any(row["item_id"] == "place:early-market" and row["start"] < 18 * 60 for row in candidate.days[1]["activities"])
    assert_timing_notice(candidate, "place:early-market", "早集晚上不营业（营业 09:00–17:00）")


def assert_timing_notice(candidate, identity, expected):
    outcome = next(row for row in candidate.interest_outcomes if row["item_id"] == identity)
    notice, = outcome["unmet_preferences"]
    assert expected in notice
    assert any(row["text"] == notice for row in candidate.diff["soft_tradeoffs"])


@pytest.mark.parametrize("context", [
    "previous_question", "previous_write", "intervening_turn", "current_timing", "previous_answer", "other_conversation",
    "no_model_timing",
])
def test_night_market_reply_uses_model_timing_from_current_or_previous_message(client, planning_sessions, confirmed_trip, context):
    old, version = confirmed_trip
    question = "第二天晚上想加一个夜市"
    result = {"intents": [{"kind": "interest_change"}, {"kind": "question"}],
              "answer": {"text": "找到几个夜市：鼓楼夜市、老河大夜市、西司夜市，你想加入哪一个？",
                         "basis": "tools", "evidence": [0]}}
    if context == "previous_write":
        question += "，多打车"
        result["requirement_changes"] = [req("transport_modes", ["taxi"], "多打车")]
    elif context == "previous_answer":
        result["answer"]["text"] = "鼓楼夜市也在市区。"
    first, _ = send(client, script=[search_catalog("夜市"), result, result], text=question, trip=old.trip_id)
    assert bool(first["applied"]) == (context == "previous_write")
    if context == "intervening_turn":
        send(client, {"intents": [{"kind": "smalltalk"}]}, text="谢谢", conversation=first["conversation_id"])
    text = "第二天上午去鼓楼夜市" if context == "current_timing" else "鼓楼夜市"
    timing = {"quote": "第二天上午", "date_quote": "第二天", "period": "上午"} if context == "current_timing" else SECOND_EVENING
    change = {"interest_changes": [interest("add", "place:night-market", "鼓楼夜市", priority="want",
                                           timing=None if context == "no_model_timing" else timing)]}
    conversation = {"trip": old.trip_id} if context == "other_conversation" else {"conversation": first["conversation_id"]}
    second, _ = send(client, script=[search_catalog("鼓楼夜市"), change, change], text=text, **conversation)
    with planning_sessions() as session:
        snapshot = session.get(InterestSnapshot, UUID(second["versions"]["interest_snapshot_id"]))
        expression = next(row["expression"] for row in snapshot.entries if row["item_id"] == "place:night-market")
    assert expression["channel"] == "text" and expression["quote"] == "鼓楼夜市"
    if context in ("previous_question", "previous_write", "previous_answer"):
        assert expression["timing"] == {"date": str(SECOND), "date_label": "第二天", "time_label": "晚上", "start": "18:00", "end": "22:00"}
        assert expression["timing_quote"] == question and expression["quote_turn"] == "previous"
        assert not second["rejected"]
        if context == "previous_question":
            job = queued(planning_sessions, second["job"]["job_id"], [SECOND])
            assert worker(planning_sessions).run_once(job_id=job.job_id)
            candidate = saved_candidate(planning_sessions, job)
            assert candidate.days[0] == version.content["days"][0]
            assert any(row["item_id"] == "place:night-market" and row["start"] >= 18 * 60 for row in candidate.days[1]["activities"])
    elif context == "current_timing":
        assert expression["timing"]["time_label"] == "上午" and expression["timing_quote"] == text
        assert "quote_turn" not in expression
        queued(planning_sessions, second["job"]["job_id"], [SECOND])
    else:
        assert not {"timing", "timing_quote", "quote_turn"}.intersection(expression)
        expected = [] if context == "no_model_timing" else ["timing_not_in_quote"]
        assert [row["reason"] for row in second["rejected"] if row["kind"] == "interest_timing"] == expected


def test_evening_cannot_fit_before_return_and_rounds_suggested_end(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    with planning_sessions.begin() as session:
        session.get(Place, "night-market").suggested_stay_min = 90
    send(client, {"requirement_changes": [req("day_windows", {
        "default": WINDOWS["default"], "overrides": {str(SECOND): {"start": "09:00", "end": "20:00"}},
    }, "晚上八点结束")]}, text="第二天晚上八点结束", trip=old.trip_id)
    change = {"interest_changes": [interest("add", "place:night-market", "鼓楼夜市", priority="must",
                                           timing=SECOND_EVENING)]}
    response, _ = send(client, script=[search_catalog("鼓楼夜市"), change, change],
                       text="第二天晚上想去鼓楼夜市逛逛", trip=old.trip_id)
    job = queued(planning_sessions, response["job"]["job_id"], [SECOND])
    provider = FixtureTransferProvider({("place:night-market", "place:end"): Estimate(115, "walk", {"kind": "fixture"})}, default_minutes=5)
    assert worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    assert_timing_notice(candidate, "place:night-market", "第二天行程 20:00 结束，晚上时段放不下。可以把当天结束时间延后到 21:30 左右再试")


def test_timing_keeps_generic_reason_when_visit_and_return_can_fit_in_isolation():
    day = str(SECOND)
    entry = {"item_id": "market", "title": "夜市", "priority": "want", "expression": {"timing": {
        "date": day, "start": "18:00", "end": "22:00", "time_label": "晚上"}}}
    option = Activity(activity_id="market-visit", kind="visit", item_id="market", satisfies_items=["market"],
                      loc_id="end", earliest_start=600, latest_end=1320, duration_min=60, origin="basket")
    snapshot = {"entries": [entry], "document": document(dates=SPAN), "date": day,
                "days": [{"date": day, "window_start": 540, "window_end": 1200, "end": {"loc_id": "end"}}],
                "activities": [option.model_dump()], "activity_details": {"market-visit": {"place_id": "market"}},
                "available_facts": {}, "transfers": []}
    days = [{"activities": [{"satisfies_items": ["market"], "date": day, "start": 660, "end": 720},
                            {"satisfies_items": ["must-show"], "date": day, "start": 1080, "end": 1200}]}]
    notice, = timing_tradeoffs(snapshot, days)
    assert "期望时段未能与本次条件及其他安排同时满足" in notice["text"]


def test_undated_evening_preference_checks_every_day_window():
    entry = {"item_id": "market", "title": "夜市", "priority": "want", "expression": {"timing": {
        "start": "18:00", "end": "22:00", "time_label": "晚上"}}}
    snapshot = {"entries": [entry], "document": document(dates=SPAN), "date": str(FIRST), "activities": [],
                "days": [{"date": str(day), "window_start": 540, "window_end": 1020, "end": {"loc_id": "end"}}
                         for day in (FIRST, SECOND)], "transfers": []}
    days = [{"activities": [{"satisfies_items": ["market"], "date": str(FIRST), "start": 660}]}]
    notice, = timing_tradeoffs(snapshot, days)
    assert "第一天行程 17:00 结束，晚上时段放不下" in notice["text"]
    assert "第二天行程 17:00 结束，晚上时段放不下" in notice["text"]


def test_date_miss_does_not_count_a_matched_time_as_another_miss():
    entry = {"item_id": "market", "title": "夜市", "priority": "want", "expression": {"timing": {
        "date": str(SECOND), "date_label": "第二天", "start": "18:00", "end": "22:00", "time_label": "晚上"}}}
    snapshot = {"entries": [entry], "document": document(dates=SPAN), "planner_input": {"policy_version": "s19-v1"}}
    days = [{"activities": [{"satisfies_items": ["market"], "date": str(FIRST), "start": 1080}]}]
    notice, = timing_tradeoffs(snapshot, days)
    assert "未能排在第二天。" in notice["text"] and "晚上" not in notice["text"]


def test_earliest_visit_end_includes_required_park_entry_time():
    parent = Activity(activity_id="entry", kind="park_visit", item_id=None, satisfies_items=[], loc_id="gate",
                      earliest_start=1080, latest_end=1320, duration_min=80, origin="system", entry_only=True)
    child = Activity(activity_id="visit", kind="visit", item_id="courtyard", satisfies_items=["courtyard"],
                     parent_activity_id="entry", loc_id="courtyard", earliest_start=1020, latest_end=1320,
                     duration_min=60, origin="basket")
    assert earliest_visit_end(child.model_dump(), {"entry": parent.model_dump()}, {"window_start": 540}, 1080, 1319) == (1160, "gate")


def test_spoken_remove_and_add_keep_second_day_and_evening(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    removal, _ = send(client, {"interest_changes": [interest("remove", "place:end", "不去龙亭了")]},
                      text="第二天不去龙亭了", trip=old.trip_id)
    removed_job = queued(planning_sessions, removal["job"]["job_id"], [SECOND])
    text = "第二天晚上想加一个夜市"
    added_interest = {"interest_changes": [interest("add", "place:night-market", "加一个夜市", priority="want",
                                                   timing=SECOND_EVENING)]}
    addition, _ = send(client, script=[search_catalog("鼓楼夜市"), added_interest, added_interest], text=text, trip=old.trip_id)
    job = queued(planning_sessions, addition["job"]["job_id"], [SECOND])
    assert job_result(planning_sessions, removed_job)["status"] == "invalidated"
    with planning_sessions() as session:
        snapshot = session.get(InterestSnapshot, UUID(addition["versions"]["interest_snapshot_id"]))
        entry = next(row for row in snapshot.entries if row["item_id"] == "place:night-market")
    assert entry["expression"]["timing"] == {"date": str(SECOND), "date_label": "第二天", "time_label": "晚上", "start": "18:00", "end": "22:00"}
    assert entry["expression"]["timing_quote"] == text
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    row = next(row for row in candidate.days[1]["activities"] if row["item_id"] == "place:night-market")
    assert row["start"] >= 18 * 60
    assert candidate.diff["activities"][row["activity_id"]]["title"] == "鼓楼夜市"
    assert any(candidate.diff["activities"][identity]["title"] == "龙亭" for identity in candidate.diff["removed"])


def test_patch_and_card_merge_distinct_dates(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    with planning_sessions.begin() as session:
        trip = session.get(Trip, old.trip_id)
        revision = trip.requirement_revision
    change = {**req("day_windows", WINDOWS, ""), "provenance": {"channel": "text"}}
    change.pop("quote")
    result = client.patch(f"/api/v2/trips/{old.trip_id}/requirements", headers=OWNER,
                          json={"expected_revision": revision, "changes": [change]})
    assert result.status_code == 200, result.text
    previous = queued(planning_sessions, result.json()["adjustment"]["job_id"], [SECOND])
    with planning_sessions.begin() as session:
        question = ask_question(session, old.trip_id, ["day_windows"], {"title": "第一天几点出发？"}, reask=True)
        question_id = question.question_id
    change["value"] = {**WINDOWS, "overrides": {**WINDOWS["overrides"], str(FIRST): {"start": "10:30", "end": "22:00"}}}
    change.pop("provenance")
    result = client.post(f"/api/v2/questions/{question_id}/answers", headers=OWNER,
                         json={"expected_revision": result.json()["revision"], "answers": [change]})
    assert result.status_code == 200, result.text
    queued(planning_sessions, result.json()["adjustment"]["job_id"], [FIRST, SECOND])
    assert job_result(planning_sessions, previous)["status"] == "invalidated"


def test_difference_threshold_fees_and_outside_scope_review():
    def activity(identity, day, start):
        return {"activity_id": identity, "date": str(day), "start": start, "end": start + 30}

    third = "2026-11-21"
    old = [{"date": str(FIRST), "activities": [activity("fixed", FIRST, 600)]},
           {"date": str(SECOND), "activities": [activity("move", SECOND, 600), activity("gone", SECOND, 700)]},
           {"date": third, "activities": [activity("same", third, 600)]}]
    new = [deepcopy(old[0]), {"date": str(SECOND), "activities": [activity("new", SECOND, 600)]},
           {"date": third, "activities": [activity("move", third, 605), activity("same", third, 604)]}]
    context = {"base": {"days": old, "costs": {"items": [{"date": third, "amount_minor": 100, "known": True}]}},
               "scope": {"dates": [str(SECOND), third]}, "states": {}}
    result = diff(context, new, {"items": [{"date": third, "amount_minor": 300, "known": True}]})
    assert result["added"] == ["new"] and result["removed"] == ["gone"]
    assert [row["activity_id"] for row in result["moved_day"]] == ["move"]
    assert [row["activity_id"] for row in result["time_changed"]] == ["move"]
    assert result["cost_change"]["after_known"] == 300
    assert not check_preserved({"replan": context}, new)
    new[0]["activities"][0]["start"] += 1
    assert check_preserved({"replan": context}, new)[0]["code"] == "protected_day_changed"
