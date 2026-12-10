import asyncio
import json
from copy import deepcopy
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ScriptedModelClient
from bianliang.content.models import CatalogItem, OpeningRule, Place
from bianliang.itinerary.confirmation import confirm
from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs import service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planner.contract import ScheduledActivity
from bianliang.planner.solver import solve
from bianliang.planning.prepare import clock_minute
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.requirements import service as requirements
from bianliang.workspace import lodging
from bianliang.workspace.models import Trip
from bianliang.workflow.models import AgentTurn
from bianliang.workflow.schemas import SendMessage
from bianliang.workflow.service import send_message
from tests.assistant_helpers import interest, req, send
from tests.itinerary_helpers import frozen_body, lifecycle, post_event
from tests.planning_helpers import DAY, at, document, enqueue, lunch, worker
from tests.test_replan_s10 import formal, job_result, replan, saved_candidate
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch, db_session, planning_catalog):
    db_session.commit()
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("09:00"))
    monkeypatch.setattr("bianliang.workflow.state.local_today", lambda: DAY)
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: DAY)


def message(client, trip_id, text, **request):
    return send(client, {"intents": [{"kind": "feedback"}], "replan_request": {"quote": text, **request}},
                text=text, trip=trip_id)[0]


def response_job(sessions, response):
    effect = next(row for row in response["applied"] if row["kind"] == "replan")
    with sessions() as session:
        job = session.get(PlanningJob, UUID(effect["job_id"]))
        assert job.kind == "replan" and job.idempotency_key == response["turn_id"]
        return job


def test_removing_temple_replans_after_actual_baogong_visit(client, planning_sessions, planning_catalog, monkeypatch):
    day = date(2026, 11, 20)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("12:30", day))
    monkeypatch.setattr("bianliang.workflow.state.local_today", lambda: day)
    monkeypatch.setattr("bianliang.planning.replan.local_today", lambda: day)
    stops = {
        "place:baogong": ("包公祠", "12:31", 60, "08:00"),
        "place:temple": ("大相国寺", "13:41", 60, "08:00"),
        "place:court": ("开封府", "15:20", 150, "08:00"),
        "place:dragon": ("龙亭景区", "18:11", 90, "17:48"),
        "place:pagoda": ("铁塔景区", None, 120, "15:31"),
    }
    for item_id, (title, _, _, opens) in stops.items():
        place_id = item_id.split(":")[1]
        place = planning_catalog.place(place_id)
        place.name = title
        if place_id == "baogong":
            place.latitude, place.longitude, place.coordinate_system = 34.8, 114.3, "gcj02"
        planning_catalog.session.get(CatalogItem, item_id).title = title
        planning_catalog.opening(place_id, start=opens, day=day)
    planning_catalog.session.commit()
    planned_starts = {item_id: clock_minute(start) for item_id, (_, start, _, _) in stops.items() if start}
    doc = document(dates={"start_date": str(day), "end_date": str(day)},
                   day_windows={"default": {"start": "12:00", "end": "20:00"}, "overrides": {}},
                   visit_durations={item_id: {"minutes": minutes} for item_id, (_, _, minutes, _) in stops.items()})
    selections = [(item_id, "must" if item_id in planned_starts else "want") for item_id in stops]
    with planning_sessions.begin() as session:
        initial = enqueue(session, selections, doc)

    def original_engine(problem):
        result = solve(problem)
        result.schedule = [ScheduledActivity(activity_id=row.activity_id, date=day,
                           start=planned_starts[row.item_id], end=planned_starts[row.item_id] + row.duration_min)
                           for row in problem.activities if row.item_id in planned_starts]
        return result

    provider = FixtureTransferProvider(default_minutes=9)
    worker(planning_sessions, provider=provider, engine=original_engine).run_once(job_id=initial.job_id)
    candidate = saved_candidate(planning_sessions, initial)
    assert candidate and candidate.status == "confirmable", job_result(planning_sessions, initial)
    assert {row["item_id"]: row["start"] for row in candidate.day["activities"]} == planned_starts
    with planning_sessions() as session:
        receipt, _ = confirm(session, initial.trip_id, OWNER_REF, frozen_body(session, candidate))
        assert receipt.itinerary_version.version_no == 1
    lifecycle(client, initial.trip_id, "start")
    baogong = candidate.day["activities"][0]
    assert baogong["item_id"] == "place:baogong" and (baogong["start"], baogong["end"]) == (751, 811)
    for version, (kind, clock) in enumerate([("arrived", "12:28"), ("started", "12:28"), ("completed", "12:30")]):
        post_event(client, candidate, baogong["activity_id"], kind, version=version, occurred_at=at(clock, day).isoformat())

    text = "大相国寺我们不去了，帮我重新安排一下下午"
    payload = {"interest_changes": [interest("remove", "place:temple", "大相国寺我们不去了")],
               "replan_request": {"quote": text, "day_refs": ["today"]}}
    response, _ = send(client, payload, text=text, trip=initial.trip_id)
    assert not response["proposals"] and response["job"], response["rejected"]
    with planning_sessions() as session:
        job = session.get(PlanningJob, UUID(response["job"]["job_id"]))
    assert job.scope["anchor"]["time"] == "12:30"
    worker(planning_sessions, provider=provider).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    rows = {row["item_id"]: row for row in saved.day["activities"]}
    assert set(rows) == {"place:baogong", "place:court", "place:pagoda", "place:dragon"}
    assert rows["place:baogong"] == {**baogong, "start": 748, "end": 750}
    court_start = rows["place:court"]["start"]
    assert clock_minute(job.scope["anchor"]["time"]) <= court_start < baogong["end"]
    assert rows["place:baogong"]["end"] <= court_start
    assert baogong["activity_id"] not in {row["activity_id"] for row in saved.diff["time_changed"]}
    assert baogong["activity_id"] not in saved.diff["activities"]
    assert "预计 12:30 结束" not in response["display_text"]
    with planning_sessions() as session:
        receipt, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert receipt.itinerary_version.version_no == 2
        assert receipt.itinerary_version.content["days"][0]["activities"] == saved.day["activities"]


@pytest.mark.parametrize(("arrival_delta", "extension"), [(27, 0), (27, 30), (-5, 0)])
def test_actual_start_and_extension_change_candidate_and_confirmed_times(client, planning_sessions, monkeypatch, arrival_delta, extension):
    candidate, original = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "must")],
        document(visit_durations={"place:park": {"minutes": 60}, "place:otherpark": {"minutes": 60}}))
    lifecycle(client, candidate.trip_id, "start")
    first, later = sorted(candidate.day["activities"], key=lambda row: row["start"])
    actual = first["start"] + arrival_delta
    expected_end = first["end"] + max(0, arrival_delta) + extension
    arrival = at("00:00") + timedelta(minutes=actual)
    post_event(client, candidate, first["activity_id"], "arrived", occurred_at=arrival.isoformat())
    post_event(client, candidate, first["activity_id"], "started", version=1, location={"place_id": "end"},
               occurred_at=(arrival + timedelta(minutes=1)).isoformat())
    clock = (arrival + timedelta(minutes=2)).strftime("%H:%M")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at(clock))
    text = "今天后面重新安排" + ("，多待半小时" if extension else "")
    request = {"stay_extension": {"activity_id": first["activity_id"], "minutes": extension, "quote": "多待半小时"}} if extension else {}
    response = message(client, candidate.trip_id, text, **request)
    assert not response["rejected"] and not response["questions"]
    assert any("已开始重新安排 11 月 17 日（第 1 天）" in row["text"] for row in response["outcome_lines"])
    job = response_job(planning_sessions, response)
    assert job.scope["anchor"]["place_id"] == first["place"]["place_id"]
    assert job.scope["anchor"]["time"] == clock
    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        assert frozen.context["replan"]["stay_extensions"] == ([request["stay_extension"]] if extension else [])
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    extended = next(row for row in saved.day["activities"] if row["activity_id"] == first["activity_id"])
    following = next(row for row in saved.day["activities"] if row["activity_id"] == later["activity_id"])
    assert (extended["start"], extended["end"]) == (actual, expected_end)
    assert following["start"] == later["start"] + max(0, arrival_delta) + extension
    assert any(row["activity_id"] == first["activity_id"] for row in saved.diff["time_changed"])
    assert f"{arrival:%H:%M} 开始，预计 {expected_end // 60:02}:{expected_end % 60:02} 结束" in response["display_text"]
    followup, _ = send(client, {"intents": [{"kind": "feedback"}]}, text="可以", trip=candidate.trip_id,
                       conversation=response["conversation_id"])
    assert not followup["applied"]
    with planning_sessions() as session:
        assert session.get(Trip, candidate.trip_id).current_itinerary_version_id == original.itinerary_version_id
        receipt, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert receipt.itinerary_version.version_no == 2
        assert next(row for row in receipt.itinerary_version.content["days"][0]["activities"]
                    if row["activity_id"] == first["activity_id"]) == extended


def test_late_start_reschedules_lunch_and_excludes_unreachable_show(client, planning_sessions, planning_catalog, monkeypatch):
    planning_catalog.place("outdoor-stage", "stage", catalog=False)
    planning_catalog.program("outdoor-show", "outdoor-stage", "10:15", "10:35")
    with planning_sessions.begin() as session:
        session.get(OpeningRule, f"open:park:{DAY}").closes_at = at("11:00")
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("vendor:vendor1", "must"),
        ("program:outdoor-show", "want")], document(visit_durations={"place:park": {"minutes": 60}}))
    park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
    show = next(row for row in candidate.day["activities"] if row["item_id"] == "program:outdoor-show")
    assert park["end"] + 5 <= show["start"]
    lifecycle(client, candidate.trip_id, "start")
    actual_start = at("00:00") + timedelta(minutes=park["start"] + 27)
    post_event(client, candidate, park["activity_id"], "started", occurred_at=actual_start.isoformat())
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: actual_start)
    job = response_job(planning_sessions, message(client, candidate.trip_id, "调整今天后面的行程"))
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    rows = {row["item_id"]: row for row in saved.day["activities"]}
    assert rows["place:park"]["end"] == park["end"] + 27
    assert rows["vendor:vendor1"]["start"] >= rows["place:park"]["end"] + 5 > show["start"]
    assert "program:outdoor-show" not in rows and show["activity_id"] in saved.diff["removed"]


def test_replan_can_omit_lunch_after_its_window(client, planning_sessions):
    candidate, _ = formal(planning_sessions, [("place:park", "must")], document(meal_authorizations=lunch()))
    assert candidate.meals[0]["satisfied"]
    lifecycle(client, candidate.trip_id, "start")
    job = replan(planning_sessions, candidate.trip_id, anchor="14:30", location={"place_id": "start"})
    assert worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    meal, = saved.meals
    assert not meal["satisfied"] and meal["reason"] == "meal_outside_replan"
    assert meal["reason_text"] == "饭点不在这次调整的剩余时间里，未安排午饭"
    assert any(row["item_id"] == "place:park" for row in saved.day["activities"])


@pytest.mark.parametrize(("text", "shape"), [
    ("我们晚到了半个多小时，刚到包公祠，帮我把今天后面的重新安排一下", "planning"),
    ("今天晚了，后面的行程帮我顺延一下", "planning"),
    ("我们在包公祠想多待半小时", "group"),
])
def test_misplaced_model_requests_create_replan_and_record_normalization(client, planning_sessions, text, shape):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    first = candidate.day["activities"][0]
    post_event(client, candidate, first["activity_id"], "started")
    if shape == "planning":
        payload = {"planning_request": {"dates": [str(DAY)], "day_refs": None}}
    else:
        payload = {"planning_request": False, "intents": [{"kind": "requirement_update"}], "requirement_changes": [],
                   "groups": [{"group_key": "stay_extension", "premise": {"kind": "session_exists"}, "actions": [
                       {"kind": "replan_request", "request": {"dates": [str(DAY)], "quote": text, "walking": None,
                        "day_refs": None, "stay_extension": {"minutes": 30, "activity_id": first["activity_id"]}}}]}]}
    result = json.dumps(payload, ensure_ascii=False) if shape == "group" else payload
    response, model = send(client, result, text=text, trip=candidate.trip_id)
    assert not response["rejected"] and not response["questions"] and len(model.calls) == 1
    job = response_job(planning_sessions, response)
    assert job.scope["dates"] == [str(DAY)]
    if shape == "group":
        assert job.scope["stay_extensions"][0]["minutes"] == 30
    with planning_sessions() as session:
        turn = session.get(AgentTurn, UUID(response["turn_id"]))
        assert turn.stage == "in_trip" and turn.stop_reason == "final" and turn.result == payload
        normalized = turn.model_calls[0]["normalized"]
        assert any(row["action"] == "promoted" for row in normalized)
        if shape == "group":
            assert {"source": "replan_request.stay_extension", "action": "filled_quote"} in normalized


@pytest.mark.parametrize(("request_fields", "extension_fields", "quote", "additional_normalizations"), [
    ({"quote": "多待半小时"}, {"minutes": 30}, "多待半小时", []),
    ({"quote": "多待半小时"}, {"minutes": "30", "quote": ""}, "多待半小时",
     [{"source": "replan_request.stay_extension", "action": "minutes_to_int"}]),
    ({}, {"minutes": 30}, "我们在包公祠想多待半小时",
     [{"source": "replan_request", "action": "filled_quote"}]),
])
def test_top_level_stay_extension_normalization_creates_replan(
        client, planning_sessions, request_fields, extension_fields, quote, additional_normalizations):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    activity_id = candidate.day["activities"][0]["activity_id"]
    post_event(client, candidate, activity_id, "started")
    payload = {"replan_request": {"dates": [str(DAY)], **request_fields,
                                  "stay_extension": {"activity_id": activity_id, **extension_fields}}}

    response, model = send(client, payload, text="我们在包公祠想多待半小时", trip=candidate.trip_id)

    assert response["stop_reason"] == "final" and not response["rejected"] and len(model.calls) == 1
    job = response_job(planning_sessions, response)
    assert job.scope["stay_extensions"] == [{"activity_id": activity_id, "minutes": 30, "quote": quote}]
    with planning_sessions() as session:
        turn = session.get(AgentTurn, UUID(response["turn_id"]))
        normalized = turn.model_calls[0]["normalized"]
        assert {"source": "replan_request.stay_extension", "action": "filled_quote"} in normalized
        assert all(entry in normalized for entry in additional_normalizations)
        assert turn.result == payload


def test_stay_extension_with_unquoted_text_still_rejects_replan(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    activity_id = candidate.day["activities"][0]["activity_id"]
    post_event(client, candidate, activity_id, "started")

    response = message(client, candidate.trip_id, "多待半小时", stay_extension={
        "activity_id": activity_id, "minutes": "30", "quote": "多待一小时"})

    assert any(row.get("detail") == "quote_not_in_message" for row in response["rejected"])
    assert not any(row["kind"] == "replan" for row in response["applied"])


def test_non_decimal_stay_extension_is_rejected_with_diagnostics(client, db_session, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    activity_id = candidate.day["activities"][0]["activity_id"]
    post_event(client, candidate, activity_id, "started")
    text = "我们在包公祠想多待半小时"
    payload = {"replan_request": {"quote": text, "stay_extension": {"activity_id": activity_id, "minutes": "半小时"}}}
    model = ScriptedModelClient([payload, payload])
    body = SendMessage(event_id=uuid4().hex, text=text, trip_id=candidate.trip_id)
    diagnostics = {}

    response = asyncio.run(send_message(db_session, OWNER_REF, body, model, diagnostics=diagnostics))

    assert response["stop_reason"] == "invalid_output" and not response["applied"]
    assert len(diagnostics["model_calls"]) == 2
    for call in diagnostics["model_calls"]:
        assert call["status"] == "invalid_output"
        assert call["validation_errors"] == [{"loc": ["replan_request", "stay_extension", "minutes"], "type": "int_type"}]
    with planning_sessions() as session:
        stored = session.get(AgentTurn, UUID(response["turn_id"])).model_calls
    assert [call["validation_errors"] for call in stored] == [call["validation_errors"] for call in diagnostics["model_calls"]]
    assert all(text not in json.dumps(call["validation_errors"], ensure_ascii=False) for call in stored)


@pytest.mark.parametrize("default_window", [False, True])
def test_spoken_third_day_departure_saves_override_and_preserves_other_days(client, planning_sessions, planning_catalog, default_window):
    second, third = DAY + timedelta(days=1), DAY + timedelta(days=2)
    for place, day in (("otherpark", second), ("end", third)):
        planning_catalog.opening(place, day=day)
    doc = document(dates={"start_date": str(DAY), "end_date": str(third)},
        day_assignments={"place:park": str(DAY), "place:otherpark": str(second), "place:end": str(third)},
        visit_durations={"place:park": {"minutes": 120}, "place:otherpark": {"minutes": 60}, "place:end": {"minutes": 60}})
    if default_window:
        doc["day_windows"] = {"state": "unset", "value": None, "strength": None}
    candidate, original = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "must"), ("place:end", "must")],
                                 doc, nights=2, commitments=[("place:otherpark", second)])
    with planning_sessions() as session:
        nights = [lodging.columns(row) for row in lodging.choices(session, candidate.trip_id)]
        bookings = [lodging.columns(row) for row in lodging.commitments(session, candidate.trip_id)]
    end = "21:30" if default_window else "18:00"
    windows = {"default": {"start": "09:00", "end": end}, "overrides": {str(third): {"start": "10:00", "end": end}}}
    proposed = {"overrides": {str(third): {"start": "10:00"}}} if default_window else windows
    response, _ = send(client, {"requirement_changes": [req("day_windows", proposed, "第三天十点出发")],
        "replan_request": {"day_refs": ["day:3"], "quote": "第三天十点出发"}},
        text="第三天十点出发", trip=candidate.trip_id)
    job = response_job(planning_sessions, response)
    assert job.scope == {"dates": [str(third)]}
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        stored = requirements.current_document(session, trip)["day_windows"]
        assert stored["value"] == windows and stored["provenance"]["quote"] == "第三天十点出发"
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).requirement_revision_no == trip.requirement_revision
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    assert saved.days[:2] == original.content["days"][:2]
    assert all(row["start"] >= 600 for row in saved.days[2]["activities"])
    with planning_sessions() as session:
        assert [lodging.columns(row) for row in lodging.choices(session, candidate.trip_id)] == nights
        assert [lodging.columns(row) for row in lodging.commitments(session, candidate.trip_id)] == bookings


class WalkingProvider(FixtureTransferProvider):
    def estimate(self, origin, destination, modes, day):
        # One park is near the hotel on the first day and the other is near it on the second.
        favored = "otherpark" if day == DAY else "park"
        meters = 100 if favored in (origin.place_id, destination.place_id) else 3000
        return Estimate(5, "walk", {"kind": "fixture", "distance_m": meters, "date": str(day)})


def test_spoken_two_day_walking_scope_moves_activities_and_reports_kilometers(client, planning_sessions, planning_catalog, monkeypatch):
    second, third = DAY + timedelta(days=1), DAY + timedelta(days=2)
    for day in (second, third):
        for place in ("park", "otherpark", "end", "start"):
            planning_catalog.opening(place, day=day)
    planning_catalog.place("completed")
    planning_catalog.opening("completed")
    doc = document(dates={"start_date": str(DAY), "end_date": str(third)},
        day_assignments={"place:end": str(third), "place:completed": str(DAY)},
        visit_durations={"place:park": {"minutes": 60}, "place:otherpark": {"minutes": 60},
                         "place:end": {"minutes": 30}, "place:completed": {"minutes": 15}})
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must"), ("place:end", "must"), ("place:completed", "must")], doc)
        trip = session.get(Trip, job.trip_id)
        from bianliang.workspace.lodging_schemas import OvernightWrite
        from bianliang.jobs.schemas import CreateJob
        for day in (DAY, second):
            lodging.put_overnight(session, trip.trip_id, OWNER_REF, day, OvernightWrite(expected_lodging_revision=trip.lodging_revision,
                kind="user_booked", place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"}, provenance={"channel": "card"}))
        job, _ = jobs.create_job(session, trip.trip_id, OWNER_REF, CreateJob(kind="initial", idempotency_key="original"))

    def original_engine(problem):
        result = solve(problem)
        # A valid original plan assigns the two free targets opposite to the later walking preference.
        result.schedule = []
        from bianliang.planner.contract import ScheduledActivity
        for item, day in (("place:park", DAY), ("place:otherpark", second), ("place:end", third)):
            activity = next(row for row in problem.activities if row.item_id == item and row.date == day)
            result.schedule.append(ScheduledActivity(activity_id=activity.activity_id, date=day, start=600, end=600 + activity.duration_min))
        completed = next(row for row in problem.activities if row.item_id == "place:completed")
        result.schedule.append(ScheduledActivity(activity_id=completed.activity_id, date=DAY, start=545, end=560))
        return result
    worker(planning_sessions, provider=WalkingProvider(), engine=original_engine).run_once(job_id=job.job_id)
    candidate = saved_candidate(planning_sessions, job)
    assert candidate.status == "confirmable"
    with planning_sessions() as session:
        receipt, _ = confirm(session, job.trip_id, OWNER_REF, frozen_body(session, candidate))
    original = receipt.itinerary_version
    with planning_sessions() as session:
        original_walking_limit = deepcopy(session.get(PlanningInputSnapshot, job.input_snapshot_id).requirement_document["walking_limit"])
    lifecycle(client, candidate.trip_id, "start")
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: at("09:30"))
    protected = next(row for row in candidate.days[0]["activities"] if row["item_id"] == "place:completed")
    post_event(client, candidate, protected["activity_id"], "completed", location={"place_id": "start"},
               occurred_at=at("09:20").isoformat())
    response = message(client, candidate.trip_id, "今天和明天都少走路", day_refs=["today", "tomorrow"], walking="reduce")
    fresh = response_job(planning_sessions, response)
    assert fresh.scope["dates"] == [str(DAY), str(second)] and fresh.scope["walking"] == "reduce"
    worker(planning_sessions, provider=WalkingProvider()).run_once(job_id=fresh.job_id)
    saved = saved_candidate(planning_sessions, fresh)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, fresh)
    assert saved.days[2] == original.content["days"][2]
    assert next(row for row in saved.days[0]["activities"] if row["activity_id"] == protected["activity_id"]) == protected
    assert len(saved.diff["moved_day"]) == 2
    delta = saved.diff["walking_change"]
    assert delta["reduced"] and delta["delta_km"] < 0 and "公里" in delta["text"]
    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, fresh.input_snapshot_id)
        assert frozen.fact_snapshot["planner_input"]["reduce_walking_dates"] == [str(DAY), str(second)]
        assert frozen.requirement_document["walking_limit"] == original_walking_limit


def test_missing_location_only_asks_position_and_creates_no_task(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    with planning_sessions() as session:
        count = session.scalar(select(func.count()).select_from(PlanningJob))
    response = message(client, candidate.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    assert not any(row["kind"] == "replan" for row in response["applied"])
    assert len(response["questions"]) == 1
    assert response["questions"][0]["card"]["title"] == "你现在在哪里？"
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(PlanningJob)) == count


def test_position_question_answer_resumes_replan_without_changing_trip_start(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    question = response["questions"][0]
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        before = requirements.current_document(session, trip)
        revision = trip.requirement_revision
    answer = client.post(f"/api/v2/questions/{question['question_id']}/answers", headers=OWNER, json={
        "expected_revision": revision, "answers": [{"field": "start_point", "state": "value",
        "value": {"place_id": "park", "label": "Here", "coordinate_system": "unknown"}}]})
    assert answer.status_code == 200, answer.text
    assert answer.json()["next_question"] is None and answer.json()["next_step"] is None
    effect = next(row for row in answer.json()["applied"] if row["kind"] == "replan")
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        assert trip.requirement_revision == revision and requirements.current_document(session, trip) == before
        job = session.get(PlanningJob, UUID(effect["job_id"]))
        assert job.scope["anchor"]["place_id"] == "park" and job.scope["anchor"]["time"] == "09:00"
        assert job.idempotency_key == response["turn_id"]
    worker(planning_sessions).run_once(job_id=job.job_id)
    assert saved_candidate(planning_sessions, job).status == "confirmable"


def test_date_scope_question_does_not_change_trip_dates(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "少走路", walking="reduce")
    question = response["questions"][0]
    result = client.post(f"/api/v2/questions/{question['question_id']}/answers", headers=OWNER, json={
        "expected_revision": response["versions"]["requirement_revision"], "answers": [{"field": "dates", "state": "value",
        "value": {"start_date": str(DAY), "end_date": str(DAY)}}]})
    assert result.status_code == 200, result.text
    assert result.json()["next_question"] is None and result.json()["next_step"] is None
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        assert trip.requirement_revision == response["versions"]["requirement_revision"]
        questions = requirements.list_questions(session, trip.trip_id)
        assert [row.card["title"] for row in questions] == ["你现在在哪里？"]


@pytest.mark.parametrize("has_position", [False, True])
def test_conversation_date_answer_uses_card_scope_without_resizing_trip(client, planning_sessions, has_position):
    candidate, _ = formal(planning_sessions)
    if has_position:
        lifecycle(client, candidate.trip_id, "start")
        park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
        post_event(client, candidate, park["activity_id"], "started")
    initial = message(client, candidate.trip_id, "少走路", walking="reduce")
    assert initial["questions"][0]["card"]["purpose"] == "replan_dates"
    reply, _ = send(client, {"requirement_changes": [req("dates", {"start_date": str(DAY), "end_date": str(DAY)}, "今天")]},
                    text="今天", trip=candidate.trip_id, conversation=initial["conversation_id"])
    assert not reply["rejected"]
    assert reply["versions"]["requirement_revision"] == initial["versions"]["requirement_revision"]
    if has_position:
        assert not reply["questions"]
        job = response_job(planning_sessions, reply)
        assert job.scope["dates"] == [str(DAY)] and job.scope["walking"] == "reduce"
    else:
        assert [question["card"]["purpose"] for question in reply["questions"]] == ["replan_location"]
        assert reply["questions"][0]["card"]["replan_request"]["dates"] == [str(DAY)]


def test_replan_message_event_replay_creates_one_job(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "started")
    result = {"replan_request": {"day_refs": ["today"], "walking": "reduce", "quote": "今天少走路"}}
    first, _ = send(client, result, text="今天少走路", trip=candidate.trip_id, event="same-replan-turn")
    replay, model = send(client, result, text="今天少走路", trip=candidate.trip_id, event="same-replan-turn")
    assert first == replay and not model.calls
    with planning_sessions() as session:
        assert session.scalar(select(func.count()).select_from(PlanningJob).where(PlanningJob.kind == "replan")) == 1


def test_page_date_scopes_walking_without_guessing_other_dates(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "arrived", location={"place_id": "park"})
    response, _ = send(client, {"replan_request": {"walking": "reduce", "quote": "少走路"}}, text="少走路", trip=candidate.trip_id,
                       page_context={"route": "/trip/itinerary", "date": str(DAY)})
    job = response_job(planning_sessions, response)
    assert job.scope["dates"] == [str(DAY)]


@pytest.mark.parametrize("selected", ["completed", "later"])
def test_stay_extension_rejects_completed_or_non_next_activity(client, planning_sessions, selected):
    candidate, _ = formal(planning_sessions, [("place:park", "must"), ("place:otherpark", "must")])
    lifecycle(client, candidate.trip_id, "start")
    first, later = sorted(candidate.day["activities"], key=lambda row: row["start"])
    if selected == "completed":
        post_event(client, candidate, first["activity_id"], "completed", location={"place_id": "park"})
    target = first if selected == "completed" else later
    response = message(client, candidate.trip_id, "今天多待半小时", day_refs=["today"],
        stay_extension={"activity_id": target["activity_id"], "minutes": 30, "quote": "多待半小时"})
    assert any(row.get("detail") == "invalid_stay_extension" for row in response["rejected"])
    assert not response["questions"]


def test_shanghai_clock_converts_today_across_utc_date_boundary(client, planning_sessions, monkeypatch):
    from datetime import datetime
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "arrived", location={"place_id": "park"},
               occurred_at=at("07:20").isoformat())
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: datetime.fromisoformat("2026-11-16T23:30:00+00:00"))
    response = message(client, candidate.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    job = response_job(planning_sessions, response)
    assert job.scope["dates"] == [str(DAY)] and job.scope["anchor"]["time"] == "07:30"


def test_scoped_walking_never_overwrites_trip_walking_limit(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "started")
    response, _ = send(client, {"requirement_changes": [req("walking_limit", {"max_km": 1}, "今天少走路")],
        "replan_request": {"day_refs": ["today"], "walking": "reduce", "quote": "今天少走路"}},
        text="今天少走路", trip=candidate.trip_id)
    job = response_job(planning_sessions, response)
    assert any(row.get("reason") == "scoped_walking_only" for row in response["rejected"])
    with planning_sessions() as session:
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).requirement_document["walking_limit"]["state"] == "unset"


@pytest.mark.parametrize(("windows", "quote", "reason"), [
    ({"default": {"start": "10:00", "end": "24:00"}, "overrides": {}}, "今天十点出发", "day_windows_outside_scope"),
    ({"default": {"start": "09:00", "end": "18:00"}, "overrides": {str(DAY): {"start": "19:00", "end": "18:00"}}},
     "今天晚上七点出发", "window_crosses_midnight"),
    ({"default": {"start": "09:00", "end": "18:00"}, "overrides": {str(DAY): {"start": "09:00", "end": "10:30"}}},
     "今天十点出发", "time_not_in_quote"),
])
def test_rejected_time_change_cannot_start_a_replan(client, planning_sessions, windows, quote, reason):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "started")
    response, _ = send(client, {"requirement_changes": [req("day_windows", windows, quote)],
        "replan_request": {"day_refs": ["today"], "quote": quote}}, text=quote, trip=candidate.trip_id)
    assert not any(row["kind"] == "replan" for row in response["applied"])
    assert any(row.get("reason") == reason for row in response["rejected"])
    assert any(row.get("detail") == "replan_changes_not_saved" for row in response["rejected"])
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        assert requirements.current_document(session, trip)["day_windows"]["value"] == document()["day_windows"]["value"]


def test_scoped_replan_keeps_quoted_override_start_and_previous_end(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "started")
    quote = "今天十点出发"
    windows = {"overrides": {str(DAY): {"start": "10:00", "end": "24:00"}}}
    response, _ = send(client, {"requirement_changes": [req("day_windows", windows, quote)],
        "replan_request": {"day_refs": ["today"], "quote": quote}}, text=quote, trip=candidate.trip_id)
    assert not response["rejected"]
    job = response_job(planning_sessions, response)
    assert job.scope["dates"] == [str(DAY)]
    with planning_sessions() as session:
        saved = requirements.current_document(session, session.get(Trip, candidate.trip_id))["day_windows"]["value"]
        assert saved == {"default": {"start": "09:00", "end": "18:00"},
                         "overrides": {str(DAY): {"start": "10:00", "end": "18:00"}}}
        assert session.get(PlanningInputSnapshot, job.input_snapshot_id).requirement_document["day_windows"]["value"] == saved


def test_no_formal_itinerary_rejects_replanning(client, planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")])
    response = message(client, job.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    assert any(row.get("detail") == "no_itinerary" for row in response["rejected"])
    assert "还没有确认的行程" in response["display_text"]


def test_range_without_current_message_quote_is_rejected(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    response, _ = send(client, {"replan_request": {"day_refs": ["today"], "quote": "今天和明天都少走路", "walking": "reduce"}},
                       text="少走路", trip=candidate.trip_id)
    assert any(row.get("detail") == "quote_not_in_message" for row in response["rejected"])
    assert not response["questions"] and not any(row["kind"] == "replan" for row in response["applied"])


def test_walking_without_scope_asks_dates(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "少走路", walking="reduce")
    assert [row["card"]["title"] for row in response["questions"]] == ["要重新安排哪几天？"]


@pytest.mark.parametrize("in_span", [True, False])
def test_replan_uses_next_monday_only_when_in_trip(client, planning_sessions, planning_catalog, in_span):
    monday = date(2026, 11, 23)
    trip_day = monday if in_span else DAY
    if in_span:
        for place in ("park", "start", "end"):
            planning_catalog.opening(place, day=trip_day)
        planning_catalog.session.commit()
    candidate, _ = formal(planning_sessions, [("place:park", "must")],
                          document(dates={"start_date": str(trip_day), "end_date": str(trip_day)}))
    response = message(client, candidate.trip_id, "下周一少走点路", walking="reduce")
    if in_span:
        assert response_job(planning_sessions, response).scope["dates"] == [str(monday)]
    else:
        assert [row["card"]["title"] for row in response["questions"]] == ["要重新安排哪几天？"]
        assert not any(row["kind"] == "replan" for row in response["applied"])


@pytest.mark.parametrize("refs", [["day:3"], ["today", "today"], ["today", "day:3"]])
def test_invalid_date_scope_never_starts_job(client, planning_sessions, refs):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "这几天少走路", day_refs=refs, walking="reduce")
    assert any(row.get("detail") == "invalid_scope" for row in response["rejected"])
    assert not response["questions"]


def test_unknown_stay_activity_is_rejected(client, planning_sessions):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "今天多待半小时", day_refs=["today"],
        stay_extension={"activity_id": "invented", "minutes": 30, "quote": "多待半小时"})
    assert any(row.get("detail") == "activity_not_grounded" for row in response["rejected"])


def test_next_activity_can_be_extended_without_changing_the_formal_version(client, planning_sessions):
    candidate, original = formal(planning_sessions, [("place:park", "must")])
    first = candidate.day["activities"][0]
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, first["activity_id"], "arrived", location={"place_id": "park"})
    response = message(client, candidate.trip_id, "今天多待半小时", day_refs=["today"], stay_extension={
        "activity_id": first["activity_id"], "minutes": 30, "quote": "多待半小时"})
    job = response_job(planning_sessions, response)
    worker(planning_sessions).run_once(job_id=job.job_id)
    saved = saved_candidate(planning_sessions, job)
    assert saved and saved.status == "confirmable", job_result(planning_sessions, job)
    extended = next(row for row in saved.day["activities"] if row["activity_id"] == first["activity_id"])
    assert extended["end"] >= first["end"] + 30
    with planning_sessions() as session:
        assert session.get(Trip, candidate.trip_id).current_itinerary_version_id == original.itinerary_version_id


def test_question_answer_rejects_new_progress_until_context_is_refreshed(client, planning_sessions, db_session):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, candidate.day["activities"][0]["activity_id"], "completed")
    db_session.commit()
    answer = client.post(f"/api/v2/questions/{response['questions'][0]['question_id']}/answers", headers=OWNER, json={
        "expected_revision": response["versions"]["requirement_revision"], "answers": [{"field": "start_point", "state": "value",
        "value": {"place_id": "park", "label": "Here", "coordinate_system": "unknown"}}]})
    assert answer.status_code == 409 and answer.json()["detail"] == "replan_question_stale"


@pytest.mark.parametrize("answers", [[], ["invalid"], [{"field": "dates", "state": "unset"}]])
def test_position_question_rejects_invalid_answers(client, planning_sessions, answers):
    candidate, _ = formal(planning_sessions)
    response = message(client, candidate.trip_id, "今天少走路", day_refs=["today"], walking="reduce")
    answer = client.post(f"/api/v2/questions/{response['questions'][0]['question_id']}/answers", headers=OWNER, json={
        "expected_revision": response["versions"]["requirement_revision"], "answers": answers})
    assert answer.status_code == 422 and answer.json()["detail"] == "invalid_replan_answer"


def test_walking_distance_unknown_is_not_reported_as_zero():
    from bianliang.planning.replan import walking_change

    before = {"date": str(DAY), "transfers": [{"estimate": {"mode": "walk", "source_ref": {}}}]}
    result = walking_change({"base": {"days": [before]}, "scope": {"dates": [str(DAY)]}}, [before])
    assert result["before_km"] is None and result["after_km"] is None and result["delta_km"] is None
    assert not result["reduced"] and "未知" in result["text"]


def test_walking_diff_does_not_claim_already_traveled_distance_as_a_reduction():
    from bianliang.planning.replan import walking_change

    before = {"date": str(DAY), "transfers": [
        {"to_activity_id": "completed", "estimate": {"mode": "walk", "walking_m": 1000}},
        {"to_activity_id": "future", "estimate": {"mode": "walk", "walking_m": 2000}}]}
    after = {"date": str(DAY), "transfers": [
        {"to_activity_id": "future", "estimate": {"mode": "walk", "walking_m": 500}}]}
    result = walking_change({"base": {"days": [before]}, "scope": {"dates": [str(DAY)]},
        "states": {"completed": {"state": "completed"}}}, [after])
    assert result["basis"] == "remaining_transfer_estimates"
    assert result["before_km"] == 2 and result["after_km"] == 0.5 and result["delta_km"] == -1.5


@pytest.mark.parametrize(("elapsed", "skipped", "coordinates", "uses_place"), [
    (45, False, True, True), (61, False, True, False), (45, True, True, False), (45, False, False, False),
])
def test_latest_recent_completed_place_anchors_replan(client, planning_sessions, monkeypatch, elapsed, skipped, coordinates, uses_place):
    if coordinates:
        with planning_sessions.begin() as session:
            place = session.get(Place, "park")
            place.latitude, place.longitude, place.coordinate_system = 34.8, 114.3, "gcj02"
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
    post_event(client, candidate, park["activity_id"], "completed", occurred_at=at("09:00").isoformat())
    if skipped:
        other = next(row for row in candidate.day["activities"] if row["activity_id"] != park["activity_id"])
        post_event(client, candidate, other["activity_id"], "skipped", version=1,
                   occurred_at=at("09:05").isoformat(), location={"place_id": "end"})
    now = at("09:00") + timedelta(minutes=elapsed)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: now)
    response = message(client, candidate.trip_id, "调整今天后面的行程", day_refs=["today"])
    if uses_place:
        job = response_job(planning_sessions, response)
        assert not response["questions"] and job.scope["anchor"]["place_id"] == "park"
        assert job.scope["anchor"]["time"] == now.strftime("%H:%M")
        assert "按刚完成的park作为当前位置" in response["display_text"]
        removal, _ = send(client, {"interest_changes": [interest("remove", "vendor:vendor1", "不吃了")]},
                          text="不吃了", trip=candidate.trip_id)
        assert removal["job"] and "按刚完成的park作为当前位置" in removal["display_text"]
    else:
        assert response["questions"][0]["card"]["purpose"] == "replan_location"
        assert not any(row["kind"] == "replan" for row in response["applied"])


@pytest.mark.parametrize(("elapsed", "newer_completion", "uses_position"), [
    (10, False, True), (15, False, True), (16, False, False), (10, True, False),
])
def test_progress_position_must_be_recent_and_at_least_as_new_as_last_completion(
    client, planning_sessions, monkeypatch, elapsed, newer_completion, uses_position,
):
    with planning_sessions.begin() as session:
        place = session.get(Place, "park")
        place.latitude, place.longitude, place.coordinate_system = 34.8, 114.3, "gcj02"
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    park = next(row for row in candidate.day["activities"] if row["item_id"] == "place:park")
    position = {"lat": 34.81, "lon": 114.31, "coordinate_system": "gcj02", "label": "我的位置",
                "accuracy_m": 30, "obtained_at": at("09:00").isoformat()}
    if newer_completion:
        post_event(client, candidate, park["activity_id"], "arrived", occurred_at=at("09:00").isoformat(), location=position)
        post_event(client, candidate, park["activity_id"], "completed", version=1, occurred_at=at("09:05").isoformat())
    else:
        post_event(client, candidate, park["activity_id"], "completed", occurred_at=at("09:00").isoformat(), location=position)
    now = at("09:00") + timedelta(minutes=elapsed)
    monkeypatch.setattr("bianliang.workflow.replanning.current_time", lambda: now)
    response = message(client, candidate.trip_id, "调整今天后面的行程", day_refs=["today"])
    assert not response["questions"]
    anchor = response_job(planning_sessions, response).scope["anchor"]
    if uses_position:
        assert anchor["label"] == position["label"] and anchor["lon"] == position["lon"]
    else:
        assert anchor["place_id"] == "park" and "按刚完成的park作为当前位置" in response["display_text"]


@pytest.mark.parametrize("mode", ["resume", "stale", "mixed", "no_question"])
def test_conversation_location_answer_is_scoped_to_replan(client, planning_sessions, mode):
    candidate, _ = formal(planning_sessions)
    lifecycle(client, candidate.trip_id, "start")
    request_text = "第一楼不去了，帮我重新安排今天后面"
    initial_payload = {"interest_changes": [interest("remove", "vendor:vendor1", "第一楼不去了")]}
    if mode != "no_question":
        initial_payload["replan_request"] = {"day_refs": ["today"], "quote": request_text}
    initial, _ = send(client, initial_payload, text=request_text, trip=candidate.trip_id)
    assert bool(initial["questions"]) == (mode != "no_question") and not initial["proposals"]
    assert initial["applied"][0]["action"] == "remove"
    if mode == "stale":
        post_event(client, candidate, kind="skipped")
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        before = requirements.current_document(session, trip)
        revision = trip.requirement_revision
    text = "刚从包公祠出来"
    changes = [req("start_point", {"place_id": "park", "label": "包公祠", "coordinate_system": "unknown"}, text)]
    if mode == "mixed":
        text += "，共三个人"
        changes.append(req("party", {"size": 3}, "共三个人"))
    response, _ = send(client, {"intents": [{"kind": "requirement_update"}], "requirement_changes": changes},
                       text=text, trip=candidate.trip_id, conversation=initial["conversation_id"])
    with planning_sessions() as session:
        trip = session.get(Trip, candidate.trip_id)
        after = requirements.current_document(session, trip)
        assert trip.requirement_revision == revision + (mode in ("mixed", "no_question"))
        if mode == "no_question":
            assert after["start_point"]["value"]["place_id"] == "park"
        else:
            assert after["start_point"] == before["start_point"]
        if mode == "mixed":
            assert after["party"]["value"]["size"] == 3
    if mode == "stale":
        assert any(row.get("detail") == "replan_question_stale" for row in response["rejected"])
        assert not any(row["kind"] == "replan" for row in response["applied"])
    elif mode in ("resume", "mixed"):
        assert not response["questions"] and not response["rejected"]
        assert response_job(planning_sessions, response).scope["anchor"]["place_id"] == "park"
        assert "已按你在包公祠重新安排今天后面的行程" in response["display_text"]
