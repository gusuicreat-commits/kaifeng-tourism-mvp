from copy import deepcopy
from datetime import date
from uuid import UUID

import pytest

from bianliang.content.models import CatalogItem
from bianliang.jobs.models import PlanningJob
from bianliang.planning.replan import check_preserved, diff
from bianliang.requirements.service import ask_question
from bianliang.workspace.models import Trip
from bianliang.workflow.interest_timing import interest_timing
from tests.assistant_helpers import accept, interest, req, search_catalog, send
from tests.itinerary_helpers import lifecycle
from tests.planning_helpers import at, document, worker
from tests.test_lodging import lodging_body
from tests.test_replan_s10 import formal, job_result, saved_candidate
from tests.test_workspace import OWNER, create_trip, put_item, confirm

FIRST, SECOND = date(2026, 11, 19), date(2026, 11, 20)
SPAN = {"start_date": str(FIRST), "end_date": str(SECOND)}
WINDOWS = {"default": {"start": "09:00", "end": "22:00"},
           "overrides": {str(SECOND): {"start": "10:00", "end": "22:00"}}}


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
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 2}, "少走点路", strength="soft"),
                                                          req("transport_modes", ["taxi"], "多打车")]},
                       text="明天少走点路，多打车", trip=old.trip_id)
    queued(planning_sessions, response["job"]["job_id"], [FIRST, SECOND])
    assert any("影响全部剩余日期" in row["text"] for row in response["outcome_lines"])
    with planning_sessions() as session:
        assert session.get(PlanningJob, UUID(first["job"]["job_id"])).status == "invalidated"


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


def test_clear_timing_and_confirm_snapshot(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    trip = client.get(f"/api/v2/trips/{old.trip_id}", headers=OWNER).json()
    updated = put_item(client, trip, "place:end", expression={"timing": {"date": str(SECOND), "start": "18:00", "end": "22:00"}})
    accepted = confirm(client, updated)
    original = queued(planning_sessions, accepted["trip"]["latest_adjustment"]["job_id"], [SECOND])
    updated = put_item(client, accepted["trip"], "place:end", expression={})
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
    addition = {"interest_changes": [interest("add", "place:early-market", "一定要去早集", priority="must")]}
    response, _ = send(client, script=[search_catalog("早集"), addition, addition], text=text, trip=old.trip_id)
    accepted = accept(client, response["proposals"][0])
    job = queued(planning_sessions, accepted["job_id"], [SECOND])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, job)
    assert any(row["item_id"] == "place:early-market" and row["start"] < 18 * 60 for row in candidate.days[1]["activities"])
    assert any("早集未能排在晚上" in row["text"] for row in candidate.diff["soft_tradeoffs"])


def test_remove_and_add_proposals_keep_second_day_and_evening(client, planning_sessions, confirmed_trip):
    old, _ = confirmed_trip
    removal, _ = send(client, {"interest_changes": [interest("remove", "place:end", "不去龙亭了")]},
                      text="第二天不去龙亭了", trip=old.trip_id)
    removed = accept(client, removal["proposals"][0])
    removed_job = queued(planning_sessions, removed["job_id"], [SECOND])
    text = "第二天晚上想加一个夜市"
    added_interest = {"interest_changes": [interest("add", "place:night-market", "加一个夜市", priority="want")]}
    addition, _ = send(client, script=[search_catalog("鼓楼夜市"), added_interest, added_interest], text=text, trip=old.trip_id)
    accepted = accept(client, addition["proposals"][0])
    job = queued(planning_sessions, accepted["job_id"], [SECOND])
    assert job_result(planning_sessions, removed_job)["status"] == "invalidated"
    entry = next(row for row in accepted["snapshot"]["entries"] if row["item_id"] == "place:night-market")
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


@pytest.mark.parametrize(("text", "expected"), [
    ("第二天上午想去", {"date": str(SECOND), "start": "08:00", "end": "12:00"}),
    ("明天中午去", {"date": str(FIRST), "start": "11:00", "end": "14:00"}),
    ("后天下午去", {"date": str(SECOND), "start": "12:00", "end": "18:00"}),
    ("11月20日傍晚去", {"date": str(SECOND), "start": "17:00", "end": "19:30"}),
    ("20号晚上去", {"date": str(SECOND), "start": "18:00", "end": "22:00"}),
    ("2026-11-20夜里去", {"date": str(SECOND), "start": "20:00", "end": "24:00"}),
    ("夜宵去", {"start": "20:00", "end": "24:00"}),
    ("七点去夜市", {"start": "19:00"}),
    ("上午十点半去", {"start": "10:30"}),
    ("19:10 去", {"start": "19:10"}),
    ("想去夜市", {}),
])
def test_timing_parsing(text, expected):
    timing = interest_timing(text, text, SPAN, date(2026, 11, 18))
    assert {key: val for key, val in timing.items() if not key.endswith("_label")} == expected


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
