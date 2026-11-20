import json
from copy import deepcopy
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from bianliang.assistant.client import ModelReply, ToolCall
from bianliang.content import models as content
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.planner.contract import PlannerInput
from bianliang.planner.policy import POLICY
from bianliang.planner.solver import solve
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.free_time import free_periods, suggestions
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.workspace import lodging, schemas, service as workspace
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.models import BasketItem
from tests.assistant_helpers import interest, send
from tests.itinerary_helpers import BASE, OWNER_REF, confirm
from tests.planning_helpers import DAY, at, document, enqueue, entries, worker
from tests.test_planner import activity, problem
from tests.test_planning_jobs import candidate
from tests.test_workspace import OWNER

SATURDAY = date(2026, 11, 21)
SUNDAY = SATURDAY + timedelta(days=1)


def mark_location(place, offset=0):
    place.longitude, place.latitude, place.coordinate_system = 114.34 + offset, 34.8, "gcj02"
    return place


def endpoint(label):
    return {"label": label, "place_id": label, "lon": 114.34, "lat": 34.8, "coordinate_system": "gcj02"}


def route_day(activities, legs, day=DAY):
    rows = [{"activity_id": identity, "start": start, "end": end, "place": endpoint(identity),
             "parent_activity_id": parent} for identity, start, end, parent in activities]
    return {"date": str(day), "activities": rows, "start": endpoint("车站"), "end": endpoint("住宿"),
            "transfers": [{"to_activity_id": identity, "estimate": {"minutes": minutes} if minutes is not None else None}
                          for identity, minutes in legs]}


def test_free_periods_subtract_traffic_rest_and_entire_park_visit():
    day = route_day([("park", 640, 800, None), ("show", 675, 685, "park"), ("rest", 880, 900, None)],
                    [("park", 10), (None, 30)])
    window = {"window_start": 540, "window_end": 1200}
    periods = free_periods(day, window)
    assert [(start, end) for start, end, *_ in periods] == [(540, 630), (900, 1170)]
    assert periods[-1][-1]["label"] == "住宿"
    day["transfers"][0]["estimate"]["minutes"] += 1
    assert [(start, end) for start, end, *_ in free_periods(day, window)] == [(900, 1170)]
    day["transfers"][-1]["estimate"] = None
    assert free_periods(day, window) == []


def test_catalog_suggestions_require_opening_and_evidence_and_respect_limits(db_session, planning_catalog):
    for index in range(5):
        identity = f"market-{index}"
        mark_location(planning_catalog.place(identity, "night_market"), index / 1000)
        planning_catalog.opening(identity)
    for identity, offset in [("far", 1), ("no-rules", 0), ("closed", 0), ("unsourced", 0), ("deleted", 0)]:
        mark_location(planning_catalog.place(identity), offset)
    for identity in ("deleted", "far", "unsourced"):
        planning_catalog.opening(identity)
    db_session.scalar(select(content.FactEvidence).where(content.FactEvidence.object_id == f"open:unsourced:{DAY}")).publish_status = "withdrawn"
    planning_catalog.opening("closed", "18:30", "20:00")
    mark_location(planning_catalog.place("snack", "snack", catalog=False))
    planning_catalog.opening("snack")
    planning_catalog.vendor("snack", "snack", spicy="hot")
    planning_catalog.food("snack", ["snack"])
    planning_catalog.food("no-store", [])
    planning_catalog.program("unproven-today", day=DAY + timedelta(days=1))
    day = route_day([("main", 680, 700, None), ("home", 950, 990, None)], [("main", 20), (None, 10)])
    window = {"window_start": 540, "window_end": 1100}
    facts = Facts(load_facts(db_session))
    options = suggestions(day, window, facts, document(dietary_exclusions={"state": "value", "strength": "hard",
                          "value": [{"text": "花生", "tag": None}]}), {"place:deleted", "place:market-0"})
    assert [[row["item_id"] for row in period["items"]] for period in options] == [
        ["place:market-1", "place:market-2"], ["place:market-3"]]
    item = options[0]["items"][0]
    assert item["opening"]["evidence"] and item["visit_duration"]["basis"] == "type_default"
    options = suggestions(day, window, facts, document(), set())
    assert options[0]["items"][0]["item_id"] in {"food:snack", "vendor:snack"}
    assert sum(item["place_id"] == "snack" for item in options[0]["items"]) == 1


def test_main_meal_suggestion_does_not_duplicate_authorized_meal(db_session, planning_catalog):
    mark_location(db_session.get(content.Place, "restaurant1"))
    day = route_day([], [])
    window = {"window_start": 690, "window_end": 810}
    facts = Facts(load_facts(db_session))
    assert suggestions(day, window, facts, document(), set())
    assert suggestions(day, window, facts, document(meal_authorizations={
        "meals": [{"date": str(DAY), "meal": "lunch"}]}), set()) == []


@pytest.mark.parametrize(("early_transfer", "expected"), [
    (6, ("earlier", 546)), (155, ("earlier", 695)), (185, ("later", 720)),
])
def test_minutes_trade_off_early_activity_against_detour(early_transfer, expected):
    transfers = [{"from_loc": origin, "to_loc": target, "minutes": minutes, "mode": "walk", "source_ref": {}}
                 for origin, target, minutes in [("here", "early", early_transfer), ("early", "here", 5),
                                                 ("here", "late", 5), ("late", "here", 5)]]
    activities = [activity("earlier", satisfies_items=["stop"], loc_id="early"),
                  activity("later", satisfies_items=["stop"], loc_id="late", earliest_start=720)]
    result = solve(problem(activities, transfers=transfers))
    assert [(row.activity_id, row.start) for row in result.schedule] == [expected]


@pytest.mark.parametrize("conflict", [False, True])
def test_november_21_shows_prefer_first_feasible_pair(db_session, planning_catalog, conflict):
    planning_catalog.place("garden", "theme_park").name = "清明上河园"
    planning_catalog.opening("garden", day=SATURDAY)
    planning_catalog.place("garden-stage", "stage", "garden", catalog=False)
    for identity, name, morning, afternoon in [
        ("clown", "大宋百戏•快乐小丑", ("10:30", "10:45" if conflict else "10:35"), ("14:30", "14:35")),
        ("acrobat", "大宋百戏·高杆杂技", ("10:50", "11:05"), ("14:50", "15:05")),
    ]:
        planning_catalog.program(identity, "garden-stage", *morning, day=SATURDAY).name = name
        if not conflict:
            planning_catalog.show_session(identity, *afternoon, day=SATURDAY, stage="garden-stage")
    selected = entries(db_session, [("place:garden", "must"), ("program:clown", "must"), ("program:acrobat", "must")])
    snapshot = prepare("early-shows", selected, date_document(SATURDAY), ["play"], SATURDAY, load_facts(db_session),
                       FixtureTransferProvider(default_minutes=5))
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    if conflict:
        assert result.status == "proven_conflict"
        return
    assert result.status == "feasible"
    activities = candidate_days(snapshot, result.schedule)[0]["activities"]
    assert {name for row in activities for name in row["satisfies_items"]} == {row["item_id"] for row in selected}
    times = {row.activity_id: row.start for row in result.schedule}
    assert sorted(times.values())[1:] == [630, 650]
    assert min(times.values()) < 12 * 60
    assert (POLICY.idle_minute_penalty, POLICY.travel_minute_penalty) == (1, 2)
    assert 3 * 1440 * POLICY.idle_minute_penalty < POLICY.want_base


def date_document(start, end=None):
    return document(dates={"start_date": str(start), "end_date": str(end or start)}, visit_durations={},
                    day_windows={"default": {"start": "09:00", "end": "20:00"}, "overrides": {}})


def test_two_day_suggestions_are_frozen_and_never_join_schedule(planning_sessions, planning_catalog, monkeypatch):
    for identity, name, kind, day, hours in [
        ("start", "开封北站", None, None, None),
        ("garden", "清明上河园", "scenic", SATURDAY, ("10:30", "16:00")),
        ("prefecture", "开封府", "scenic", SUNDAY, ("09:00", "20:00")),
        ("first-restaurant", "第一楼", "restaurant", SATURDAY, ("13:30", "15:30")),
        ("huang-restaurant", "黄家老店", "restaurant", SUNDAY, ("10:00", "20:00")),
        ("market", "书店街夜市", "night_market", SATURDAY, ("15:30", "20:00")),
        ("backup", "候补景点", "scenic", SATURDAY, ("15:30", "20:00")),
        ("removed", "已移除景点", "scenic", SATURDAY, ("15:30", "20:00")),
    ]:
        place = (planning_catalog.place(identity, kind, catalog=kind != "restaurant") if kind
                 else planning_catalog.session.get(content.Place, identity))
        mark_location(place).name = name
        if hours:
            planning_catalog.opening(identity, *hours, day=day)
    planning_catalog.vendor("first", "first-restaurant")
    planning_catalog.vendor("huang", "huang-restaurant")
    planning_catalog.session.commit()
    doc = date_document(SATURDAY, SUNDAY)
    doc["end_point"] = doc["start_point"]
    selected = [("place:garden", "must"), ("place:prefecture", "must"), ("vendor:first", "must"),
                ("vendor:huang", "must"), ("place:backup", "backup")]
    with planning_sessions.begin() as session:
        initial = enqueue(session, selected, doc)
        trip = workspace.get_trip(session, initial.trip_id, OWNER_REF)
        workspace.put_item(session, trip.trip_id, OWNER_REF, "place:removed", schemas.BasketItemWrite(
            expected_revision=trip.basket_revision))
        workspace.remove_item(session, trip.trip_id, OWNER_REF, "place:removed", trip.basket_revision)
        workspace.confirm_interests(session, trip.trip_id, OWNER_REF, trip.basket_revision)
        lodging.put_overnight(session, trip.trip_id, OWNER_REF, SATURDAY, OvernightWrite(
            expected_lodging_revision=0, kind="user_booked",
            place={"place_id": "end", "label": "住宿", "coordinate_system": "unknown"},
            quote={"known": True, "amount_minor": 10000}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, job_schemas.CreateJob(kind="initial", idempotency_key="s18"))
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    assert saved and saved.review["confirmable"]
    slots = saved.days[0]["free_time_suggestions"]
    assert len(slots) == 1 and slots[0]["start"] >= 14 * 60 and slots[0]["end"] == 1195
    assert [item["item_id"] for item in slots[0]["items"]] == ["place:market"]
    assert not saved.days[1]["free_time_suggestions"]
    normal_days = deepcopy(saved.days)
    for day in normal_days:
        day.pop("free_time_suggestions")
    with monkeypatch.context() as patch:
        patch.setattr("bianliang.planning.free_time.load_facts", lambda session: (_ for _ in ()).throw(RuntimeError("unavailable")))
        with planning_sessions.begin() as session:
            alternative, _ = jobs.create_job(session, saved.trip_id, OWNER_REF, job_schemas.CreateJob(
                kind="initial", idempotency_key="s18-without-suggestions"))
        assert worker(planning_sessions).run_once(job_id=alternative.job_id)
    without = candidate(planning_sessions, alternative.job_id)
    assert without.review == saved.review and without.coverage == saved.coverage
    assert without.interest_outcomes == saved.interest_outcomes
    assert [day.pop("free_time_suggestions") for day in without.days] == [[], []]
    assert without.days == normal_days


def test_three_days_with_two_interests_use_two_days_and_suggest_on_empty_day(planning_sessions, planning_catalog):
    monday = SUNDAY + timedelta(days=1)
    mark_location(planning_catalog.session.get(content.Place, "start"))
    mark_location(planning_catalog.place("promenade", "street"))
    for day in (SATURDAY, SUNDAY, monday):
        for place in ("park", "otherpark", "promenade"):
            planning_catalog.opening(place, day=day)
    planning_catalog.session.commit()
    doc = date_document(SATURDAY, monday)
    doc["end_point"] = doc["start_point"]
    selections = [("place:park", "must"), ("place:otherpark", "want")]
    with planning_sessions.begin() as session:
        initial = enqueue(session, selections, doc)
        for revision, night in enumerate((SATURDAY, SUNDAY)):
            lodging.put_overnight(session, initial.trip_id, OWNER_REF, night, OvernightWrite(
                expected_lodging_revision=revision, kind="custom_location",
                place={"place_id": "start", "label": "住宿", "coordinate_system": "unknown"},
                provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, initial.trip_id, OWNER_REF, job_schemas.CreateJob(
            kind="initial", idempotency_key="two-interests-three-days"))

    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    assert saved and saved.review["confirmable"]
    assert len(saved.days) == 3
    occupied = [day for day in saved.days if day["activities"]]
    assert len(occupied) == 2 and all(len(day["activities"]) == 1 for day in occupied)
    assert {day["activities"][0]["item_id"] for day in occupied} == {item for item, _ in selections}
    empty = next(day for day in saved.days if not day["activities"])
    assert [item["item_id"] for slot in empty["free_time_suggestions"] for item in slot["items"]] == ["place:promenade"]


def test_candidate_advice_uses_existing_agent_and_basket_workflow(client, planning_sessions, planning_catalog):
    mark_location(planning_catalog.session.get(content.Place, "park"))
    mark_location(planning_catalog.place("promenade", "street")).name = "河边街区"
    planning_catalog.opening("promenade", "13:00", "18:00")
    planning_catalog.session.commit()
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    assert saved.day["free_time_suggestions"][0]["items"][0]["item_id"] == "place:promenade"
    trip_url = f"{BASE}/{job.trip_id}"
    before = client.get(trip_url, headers=OWNER).json()
    response, model = send(client, script=[ModelReply(tool_calls=[ToolCall("candidate_detail", {
        "candidate_id": str(saved.candidate_id)})]), {"intents": [{"kind": "interest_change"}],
        "interest_changes": [interest("add", "place:promenade", "把河边街区加上", priority="want")]}],
        trip=job.trip_id, text="把河边街区加上")
    assert any("free_time_suggestions" in tool_result and "河边街区" in tool_result for call in model.calls[1:]
               if (tool_result := json.dumps(call["messages"], ensure_ascii=False)))
    assert [row["kind"] for row in response["proposals"]] == ["add_interest"]
    assert client.get(trip_url, headers=OWNER).json()["basket_revision"] == before["basket_revision"]
    confirm(client, saved)
    itinerary = client.get(f"{trip_url}/itinerary", headers=OWNER).json()
    assert itinerary["days"][0]["free_time_suggestions"] == saved.day["free_time_suggestions"]
    assert "place:promenade" not in {row["item_id"] for row in itinerary["days"][0]["activities"]}

    added = client.put(f"{trip_url}/basket/items/place:promenade", headers=OWNER, json={
        "expected_revision": before["basket_revision"], "priority": "want", "rank": None,
        "expression": {"channel": "card", "quote": "来自空闲建议"},
    }).json()
    revision = before["basket_revision"] + 1
    assert added["basket_revision"] == revision and added["needs_interest_confirmation"]
    basket_row = planning_catalog.session.scalar(select(BasketItem).where(BasketItem.item_id == "place:promenade"))
    assert basket_row.expression == {"channel": "card", "quote": "来自空闲建议"}
    assert client.post(f"{trip_url}/interests/confirm", headers=OWNER, json={"expected_revision": revision}).status_code == 200
    with planning_sessions.begin() as session:
        next_job = enqueue(session, [], trip_id=job.trip_id)
    assert worker(planning_sessions).run_once(job_id=next_job.job_id)
    updated = candidate(planning_sessions, next_job.job_id)
    assert updated and any(row["item_id"] == "place:promenade" for row in updated.day["activities"])
