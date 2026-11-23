from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.planning.models import CandidatePlan
from bianliang.planning.replan import check_preserved
from bianliang.workspace import lodging
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.models import Trip
from tests.itinerary_helpers import BASE, confirm, lifecycle, post_event
from tests.planning_helpers import document, enqueue, worker
from tests.s3_helpers import change, patch
from tests.test_workspace import OWNER


def make_confirmed(client, sessions, db_session, doc, selections, *, overnight=None):
    with sessions.begin() as session:
        job = enqueue(session, selections, doc)
        if overnight is not None:
            trip = session.get(Trip, job.trip_id)
            lodging.put_overnight(session, trip.trip_id, OWNER["X-BL-Owner"], overnight, OvernightWrite(
                expected_lodging_revision=trip.lodging_revision, kind="user_booked",
                place={"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"},
                quote={"amount_minor": 10000, "known": True}, provenance={"channel": "card"},
            ))
            job = enqueue(session, selections, trip_id=trip.trip_id)
    assert worker(sessions).run_once(job_id=job.job_id)
    candidate = load_candidate(sessions, job.job_id)
    db_session.commit()
    version_id = confirm(client, candidate)["itinerary_version"]["itinerary_version_id"]
    return candidate, version_id


def load_candidate(sessions, job_id):
    with sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job_id))
        assert candidate and candidate.status == "confirmable"
        return candidate


def itinerary(client, trip_id):
    response = client.get(f"{BASE}/{trip_id}/itinerary", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def future_day():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=10)


def test_date_change_moves_pending_activities_to_the_new_date(client, db_session, planning_catalog, planning_sessions):
    before = future_day()
    after = before + timedelta(days=1)
    for day in (before, after):
        planning_catalog.opening("park", day=day)
    candidate, version_id = make_confirmed(client, planning_sessions, db_session,
                                          document(dates={"start_date": str(before), "end_date": str(before)}),
                                          [("place:park", "must")])
    trip_id = candidate.trip_id
    activity_id = candidate.day["activities"][0]["activity_id"]
    old_day = candidate.day
    edit = patch(client, {"trip_id": trip_id}, [change("dates", {"start_date": str(after), "end_date": str(after)})])
    db_session.expire_all()
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    candidate = load_candidate(planning_sessions, job_id)
    assert [row["date"] for row in candidate.days] == [str(after)]
    activity, = candidate.day["activities"]
    assert activity["activity_id"] == activity_id
    assert candidate.diff["moved_day"] == [{"activity_id": activity_id, "from": str(before), "to": str(after)}]
    assert all(row["date"] == str(after) for row in candidate.costs["items"])
    with planning_sessions() as session:
        frozen = session.get(PlanningInputSnapshot, candidate.input_snapshot_id).fact_snapshot
    frozen["replan"].pop("retired_dates")
    assert check_preserved(frozen, [old_day, {**candidate.day, "activities": []}]) == [
        {"code": "protected_day_changed", "date": str(before)}]
    db_session.expire_all()
    confirm(client, candidate, base=version_id)
    assert [row["date"] for row in itinerary(client, trip_id)["days"]] == [str(after)]


@pytest.mark.parametrize("event_kind,state", [("arrived", "arrived"), ("started", "in_progress"),
                                             ("completed", "completed"), ("skipped", "skipped")])
def test_date_change_keeps_only_recorded_activities_on_the_old_day(
        client, db_session, planning_catalog, planning_sessions, monkeypatch, event_kind, state):
    from bianliang.workflow import replanning

    before = future_day()
    after = before + timedelta(days=1)
    for day in (before, after):
        for place in ("park", "otherpark"):
            planning_catalog.opening(place, day=day)
    original, version_id = make_confirmed(client, planning_sessions, db_session,
                                          document(dates={"start_date": str(before), "end_date": str(before)}),
                                          [("place:park", "must"), ("place:otherpark", "must")])
    history = next(row for row in original.day["activities"] if row["item_id"] == "place:park")
    lifecycle(client, original.trip_id, "start")
    post_event(client, original, history["activity_id"], event_kind, occurred_at=f"{before}T12:42:00+08:00")
    monkeypatch.setattr(replanning, "current_time", lambda: datetime.fromisoformat(f"{before}T12:43:00+08:00"))

    edit = patch(client, {"trip_id": original.trip_id}, [change("dates", {"start_date": str(after), "end_date": str(after)})])
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    replacement = load_candidate(planning_sessions, job_id)
    past, upcoming = replacement.days
    assert past["date"] == str(before) and upcoming["date"] == str(after)
    assert past["activities"] == [history]
    assert not past["transfers"]
    assert {row["item_id"] for row in upcoming["activities"]} == (
        {"place:otherpark", "place:park"} if state == "skipped" else {"place:otherpark"})
    assert all(row["activity_id"] != history["activity_id"] for row in upcoming["activities"])
    confirm(client, replacement, base=version_id, progress=1)
    saved_history, = itinerary(client, original.trip_id)["days"][0]["activities"]
    assert saved_history["progress"]["state"] == state


def test_shortening_trip_uses_return_point_and_keeps_one_rest_on_the_last_day(
        client, db_session, planning_catalog, planning_sessions):
    first = future_day()
    second = first + timedelta(days=1)
    for day in (first, second):
        planning_catalog.opening("park", day=day)
    rest = {"needed": True, "windows": [{"start": "15:00", "end": "15:30", "duration_min": 30}]}
    original, version_id = make_confirmed(client, planning_sessions, db_session,
                                          document(dates={"start_date": str(first), "end_date": str(second)}, rest=rest),
                                          [("place:park", "must")], overnight=first)
    assert original.days[0]["end"]["place_id"] == "start"
    assert original.days[0]["overnight"]["booked"]
    edit = patch(client, {"trip_id": original.trip_id}, [change("dates", {"start_date": str(first), "end_date": str(first)})])
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    replacement = load_candidate(planning_sessions, job_id)
    day, = replacement.days
    assert day["date"] == str(first) and day["end"]["place_id"] == "end"
    assert "overnight" not in day and all("night" not in row for row in replacement.costs["items"])
    rest_row, = [row for row in day["activities"] if row["kind"] == "rest"]
    old_rest, = [row for row in original.days[0]["activities"] if row["kind"] == "rest"]
    assert all(rest_row[field] == old_rest[field] for field in ("activity_id", "start", "end"))
    confirm(client, replacement, base=version_id)
    with planning_sessions() as session:
        booking, = lodging.choices(session, original.trip_id)
        assert booking.night_date == first and booking.kind == "user_booked"


def test_future_explicit_rest_change_uses_latest_time_after_confirmation(client, db_session, planning_catalog, planning_sessions):
    day = future_day()
    planning_catalog.opening("park", day=day)
    rest = {"needed": True, "windows": [{"start": "12:00", "end": "13:00", "duration_min": 60}]}
    candidate, version_id = make_confirmed(client, planning_sessions, db_session,
                                           document(dates={"start_date": str(day), "end_date": str(day)}, rest=rest),
                                           [("place:park", "must")])
    trip_id = candidate.trip_id
    new_rest = {"needed": True, "windows": [{"start": "15:00", "end": "15:30", "duration_min": 30}]}
    edit = patch(client, {"trip_id": trip_id}, [change("rest", new_rest)])
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    replacement = load_candidate(planning_sessions, job_id)
    rest_row, = [row for row in replacement.day["activities"] if row["kind"] == "rest"]
    assert (rest_row["start"], rest_row["end"]) == (900, 930)
    db_session.expire_all()
    confirm(client, replacement, base=version_id)
    saved_rest, = [row for row in itinerary(client, trip_id)["day"] if row["kind"] == "rest"]
    assert (saved_rest["start"], saved_rest["end"]) == (900, 930)


def test_rest_change_preserves_completed_rest_and_removes_pending_rest(
        client, db_session, planning_catalog, planning_sessions, monkeypatch):
    from bianliang.workflow import replanning

    day = future_day()
    planning_catalog.opening("park", day=day)
    old_rest = {"needed": True, "windows": [{"start": "12:00", "end": "13:00", "duration_min": 60},
                                           {"start": "15:00", "end": "15:30", "duration_min": 30}]}
    original, version_id = make_confirmed(client, planning_sessions, db_session,
                                          document(dates={"start_date": str(day), "end_date": str(day)}, rest=old_rest,
                                                   visit_durations={"place:park": {"minutes": 60}}),
                                          [("place:park", "must")])
    completed, _ = [row for row in original.day["activities"] if row["kind"] == "rest"]
    lifecycle(client, original.trip_id, "start")
    post_event(client, original, completed["activity_id"], "completed", occurred_at=f"{day}T13:00:00+08:00",
               location={"place_id": "park"})
    monkeypatch.setattr(replanning, "current_time", lambda: datetime.fromisoformat(f"{day}T13:05:00+08:00"))

    edit = patch(client, {"trip_id": original.trip_id}, [change("rest", {"needed": False, "windows": []})])
    job_id = UUID(edit["adjustment"]["job_id"])
    assert worker(planning_sessions).run_once(job_id=job_id)
    replacement = load_candidate(planning_sessions, job_id)
    assert [row for row in replacement.day["activities"] if row["kind"] == "rest"] == [completed]
    confirm(client, replacement, base=version_id, progress=1)

