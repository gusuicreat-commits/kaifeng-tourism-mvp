from copy import deepcopy
from datetime import timedelta
from itertools import product
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from bianliang.itinerary.errors import ItineraryError
from bianliang.itinerary.models import ProgressEvent
from bianliang.itinerary.progress import activity_progress, progress_by_activity
from bianliang.itinerary.view import affected_activities, current_time, planned_start
from bianliang.main import app
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from tests.itinerary_helpers import (
    BASE, active_candidate, confirm, confirmed_candidate, event_body, generate, lifecycle, post_event, s6_candidate,
)
from tests.planning_helpers import at
from tests.test_workspace import OWNER

PATHS = {"pending": [], "arrived": ["arrived"], "in_progress": ["arrived", "started"],
         "completed": ["arrived", "started", "completed"], "skipped": ["skipped"]}
LEGAL = {("pending", "arrived"): "arrived", ("pending", "started"): "in_progress",
         ("pending", "completed"): "completed", ("pending", "skipped"): "skipped",
         ("arrived", "started"): "in_progress", ("arrived", "completed"): "completed",
         ("arrived", "skipped"): "skipped", ("in_progress", "completed"): "completed",
         ("in_progress", "skipped"): "skipped"}


def progress_view(client, candidate, activity_id=None):
    response = client.get(f"{BASE}/{candidate.trip_id}/itinerary", headers=OWNER)
    assert response.status_code == 200, response.text
    return next(row["progress"] for row in response.json()["day"]
                if row["activity_id"] == (activity_id or candidate.day["activities"][0]["activity_id"]))


@pytest.mark.parametrize("state,kind", list(product(PATHS, ("arrived", "started", "completed", "skipped"))))
def test_entire_progress_transition_table(state, kind):
    events = [ProgressEvent(event_id=uuid4(), kind=event_kind, occurred_at=at("09:00"))
              for event_kind in [*PATHS[state], kind]]
    if (state, kind) in LEGAL:
        result = activity_progress(events)
        assert result == {"state": LEGAL[state, kind], "at": at("09:00"), "last_event_id": events[-1].event_id}
    else:
        with pytest.raises(ItineraryError, match="progress_transition_invalid"):
            activity_progress(events)


@pytest.mark.parametrize(("arrived", "started"), [("12:28", "12:29"), ("12:29", "12:28")])
def test_completed_progress_keeps_earliest_arrival_or_start(arrived, started):
    events = [ProgressEvent(event_id=uuid4(), kind=kind, occurred_at=at(clock))
              for kind, clock in [("arrived", arrived), ("started", started), ("completed", "12:30")]]
    assert activity_progress(events, include_started_at=True)["started_at"] == at("12:28")


@pytest.mark.parametrize("action,lifecycle_name", [("start", "in_progress"), ("finish", "finished")])
def test_lifecycle_explicit_transitions_and_persistent_idempotency(client, confirmed_candidate, action, lifecycle_name):
    candidate = confirmed_candidate
    if action == "finish":
        lifecycle(client, candidate.trip_id, "start")
    assert lifecycle(client, candidate.trip_id, action, key="retry") == {"lifecycle": lifecycle_name}
    assert lifecycle(client, candidate.trip_id, action, key="retry") == {"lifecycle": lifecycle_name}
    assert lifecycle(client, candidate.trip_id, action, status=409)["detail"] == "lifecycle_transition_invalid"
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["lifecycle"] == lifecycle_name


def test_lifecycle_rejects_wrong_order_and_key_reuse(client, s6_candidate):
    candidate = s6_candidate
    for action in ("start", "finish"):
        assert lifecycle(client, candidate.trip_id, action, status=409)["detail"] == "lifecycle_transition_invalid"
    confirm(client, candidate)
    assert lifecycle(client, candidate.trip_id, "finish", status=409)["detail"] == "lifecycle_transition_invalid"
    lifecycle(client, candidate.trip_id, "start", key="departure")
    assert lifecycle(client, candidate.trip_id, "finish", key="departure", status=409)["detail"] == "idempotency_key_reused"
    lifecycle(client, candidate.trip_id, "finish", key="end")
    assert lifecycle(client, candidate.trip_id, "start", key="departure") == {"lifecycle": "in_progress"}
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["lifecycle"] == "finished"


@pytest.mark.parametrize("lifecycle_name", ["draft", "confirmed", "finished"])
def test_progress_requires_in_progress(client, s6_candidate, lifecycle_name):
    candidate = s6_candidate
    if lifecycle_name != "draft":
        confirm(client, candidate)
    if lifecycle_name == "finished":
        lifecycle(client, candidate.trip_id, "start")
        lifecycle(client, candidate.trip_id, "finish")
    assert post_event(client, candidate, status=409)["detail"] == "trip_not_in_progress"


def test_progress_api_records_and_replays_events_without_changing_lifecycle(client, active_candidate, db_session):
    candidate = active_candidate
    assert progress_view(client, candidate) == {"state": "pending", "at": None, "last_event_id": None}
    expected = ("arrived", "in_progress", "completed")
    for revision, kind in enumerate(("arrived", "started", "completed")):
        event = post_event(client, candidate, kind=kind, version=revision, key=f"event:{revision}",
                           location={"longitude": 114.3, "latitude": 34.8, "coordinate_system": "gcj02"}, note="用户明确报告")
        assert event["kind"] == kind and event["note"] == "用户明确报告"
        assert event["provenance"]["channel"] == "card"
        assert progress_view(client, candidate)["state"] == expected[revision]
        duplicate = post_event(client, candidate, kind=kind, version=revision, key=f"event:{revision}", status=200)
        assert duplicate == event
    view = client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()
    assert view["lifecycle"] == "in_progress" and view["progress_version"] == 3
    assert post_event(client, candidate, version=2, status=409)["detail"] == "progress_version_conflict"
    assert post_event(client, candidate, version=3, status=422)["detail"] == "progress_transition_invalid"
    rows = client.get(f"{BASE}/{candidate.trip_id}/progress-events", headers=OWNER).json()
    assert [row["kind"] for row in rows] == ["arrived", "started", "completed"]
    assert [row["recorded_at"] for row in rows] == sorted(row["recorded_at"] for row in rows)
    assert db_session.scalar(select(func.count()).select_from(ProgressEvent)) == 3
    lifecycle(client, candidate.trip_id, "finish")
    assert post_event(client, candidate, kind="completed", key="event:2", status=200) == rows[-1]


@pytest.mark.parametrize("preceding,kind,state", [
    ([], "started", "in_progress"), ([], "completed", "completed"),
    (["arrived"], "completed", "completed"), (["arrived", "started"], "skipped", "skipped"),
])
def test_progress_api_accepts_forward_shortcuts_and_mid_activity_skip(client, active_candidate, preceding, kind, state):
    candidate = active_candidate
    for version, previous in enumerate(preceding):
        post_event(client, candidate, kind=previous, version=version)
    event = post_event(client, candidate, kind=kind, version=len(preceding), occurred_at="2026-11-17T10:17:00+08:00")
    assert progress_view(client, candidate) == {"state": state, "at": event["occurred_at"], "last_event_id": event["event_id"]}
    rows = client.get(f"{BASE}/{candidate.trip_id}/progress-events", headers=OWNER).json()
    assert [row["kind"] for row in rows] == [*preceding, kind]
    assert rows[-1] == event
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["progress_version"] == len(rows)


@pytest.mark.parametrize("state,kind", [
    ("arrived", "arrived"), ("in_progress", "arrived"), ("in_progress", "started"),
    ("completed", "arrived"), ("completed", "completed"), ("skipped", "arrived"),
])
def test_progress_api_rejects_repeated_or_backward_events_without_writes(client, active_candidate, state, kind):
    candidate = active_candidate
    for version, previous in enumerate(PATHS[state]):
        post_event(client, candidate, kind=previous, version=version)
    before = progress_view(client, candidate)
    events_path = f"{BASE}/{candidate.trip_id}/progress-events"
    events = client.get(events_path, headers=OWNER).json()
    assert post_event(client, candidate, kind=kind, version=len(events), status=422)["detail"] == "progress_transition_invalid"
    assert progress_view(client, candidate) == before
    assert client.get(events_path, headers=OWNER).json() == events
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["progress_version"] == len(events)


def test_correction_and_void_recompute_without_mutating_original(client, active_candidate, db_session):
    candidate = active_candidate
    arrived = post_event(client, candidate, occurred_at="2026-11-17T10:00:00+08:00")
    changed = post_event(client, candidate, kind="correction", version=1, corrects_event_id=arrived["event_id"],
                         corrected_kind="skipped", occurred_at="2026-11-17T10:15:00+08:00")
    assert progress_view(client, candidate) == {"state": "skipped", "at": changed["occurred_at"], "last_event_id": changed["event_id"]}
    void = post_event(client, candidate, kind="correction", version=2, corrects_event_id=changed["event_id"], corrected_kind="void")
    assert progress_view(client, candidate) == {"state": "pending", "at": None, "last_event_id": void["event_id"]}
    events = client.get(f"{BASE}/{candidate.trip_id}/progress-events", headers=OWNER).json()
    assert events == [arrived, changed, void]
    assert db_session.get(ProgressEvent, UUID(arrived["event_id"])).kind == "arrived"
    post_event(client, candidate, kind="correction", version=3, corrects_event_id=arrived["event_id"], corrected_kind="arrived")
    started = post_event(client, candidate, kind="started", version=4)
    void = post_event(client, candidate, kind="correction", version=5, corrects_event_id=arrived["event_id"], corrected_kind="void")
    assert progress_view(client, candidate) == {"state": "in_progress", "at": started["occurred_at"], "last_event_id": void["event_id"]}
    assert post_event(client, candidate, kind="correction", version=6, corrects_event_id=arrived["event_id"],
                      corrected_kind="completed", status=422)["detail"] == "progress_transition_invalid"
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["progress_version"] == 6
    assert progress_view(client, candidate)["state"] == "in_progress"


def test_completed_can_be_voided_and_corrections_cannot_target_another_activity(client, active_candidate):
    candidate = active_candidate
    for version, kind in enumerate(("arrived", "started", "completed")):
        completed = post_event(client, candidate, kind=kind, version=version)
    post_event(client, candidate, kind="correction", version=3, corrects_event_id=completed["event_id"], corrected_kind="void")
    assert progress_view(client, candidate)["state"] == "in_progress"
    other_id = candidate.day["activities"][1]["activity_id"]
    other_event = post_event(client, candidate, activity_id=other_id, version=4)
    assert post_event(client, candidate, kind="correction", version=5, corrects_event_id=other_event["event_id"],
                      corrected_kind="skipped", status=422)["detail"] == "progress_transition_invalid"
    assert post_event(client, candidate, kind="correction", version=5, corrects_event_id=str(uuid4()),
                      corrected_kind="void", status=422)["detail"] == "progress_transition_invalid"


def test_skipped_does_not_change_basket_or_interest_snapshot(client, active_candidate, db_session):
    candidate = active_candidate
    before = deepcopy([dict(row) for row in db_session.execute(select(BasketItem.__table__)).mappings()])
    trip = db_session.get(Trip, candidate.trip_id)
    snapshot = deepcopy(db_session.get(InterestSnapshot, trip.current_interest_snapshot_id).entries)
    post_event(client, candidate, kind="skipped")
    assert [dict(row) for row in db_session.execute(select(BasketItem.__table__)).mappings()] == before
    db_session.expire_all()
    assert db_session.get(InterestSnapshot, trip.current_interest_snapshot_id).entries == snapshot
    assert client.get(f"{BASE}/{candidate.trip_id}", headers=OWNER).json()["needs_interest_confirmation"] is False


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_progress_events_are_append_only(client, active_candidate, db_session, operation):
    post_event(client, active_candidate)
    statement = "UPDATE progress_events SET kind='skipped'" if operation == "update" else "DELETE FROM progress_events"
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(text(statement))


def test_reading_without_formal_version_returns_not_found(client, s6_candidate):
    for suffix in ("/itinerary", "/itinerary/versions/1"):
        response = client.get(f"{BASE}/{s6_candidate.trip_id}{suffix}", headers=OWNER)
        assert response.status_code == 404 and response.json()["detail"] == "itinerary_not_found"


def test_affected_annotations_use_actual_events_and_injected_clock(client, active_candidate):
    candidate = active_candidate
    day = candidate.day
    first, following = day["activities"][:2]
    session = next(row for row in day["activities"] if row["kind"] == "session")
    app.dependency_overrides[current_time] = lambda: planned_start(day, session)
    path = f"{BASE}/{candidate.trip_id}/itinerary"
    assert all(row["reason"] == "time_passed" for row in client.get(path, headers=OWNER).json()["affected"])
    app.dependency_overrides[current_time] = lambda: planned_start(day, session) + timedelta(seconds=1)
    assert {"activity_id": session["activity_id"], "reason": "session_time_passed"} in client.get(path, headers=OWNER).json()["affected"]
    late = post_event(client, candidate, occurred_at=(planned_start(day, following) + timedelta(minutes=1)).isoformat())
    assert {"activity_id": following["activity_id"], "reason": "previous_ran_late"} in client.get(path, headers=OWNER).json()["affected"]
    post_event(client, candidate, kind="correction", version=1, corrects_event_id=late["event_id"], corrected_kind="void")
    assert {"activity_id": following["activity_id"], "reason": "previous_ran_late"} not in client.get(path, headers=OWNER).json()["affected"]
    post_event(client, candidate, kind="skipped", version=2)
    assert {"activity_id": first["activity_id"], "reason": "skipped"} in client.get(path, headers=OWNER).json()["affected"]


@pytest.mark.parametrize("kind", ["arrived", "completed"])
def test_late_annotations_cross_skipped_activity_and_disappear_after_void(client, active_candidate, kind):
    candidate = active_candidate
    day = candidate.day
    first, skipped, *following = day["activities"]
    assert len(following) >= 2
    app.dependency_overrides[current_time] = lambda: planned_start(day, first)
    post_event(client, candidate, activity_id=skipped["activity_id"], kind="skipped")
    late = post_event(client, candidate, activity_id=first["activity_id"], kind=kind, version=1,
                      occurred_at=(planned_start(day, following[-1]) + timedelta(minutes=1)).isoformat())
    path = f"{BASE}/{candidate.trip_id}/itinerary"
    affected = client.get(path, headers=OWNER).json()["affected"]
    assert {row["activity_id"] for row in affected if row["reason"] == "previous_ran_late"} == {
        activity["activity_id"] for activity in following}
    assert {"activity_id": skipped["activity_id"], "reason": "skipped"} in affected
    post_event(client, candidate, kind="correction", version=2, corrects_event_id=late["event_id"], corrected_kind="void")
    assert client.get(path, headers=OWNER).json()["affected"] == [{"activity_id": skipped["activity_id"], "reason": "skipped"}]


@pytest.mark.parametrize("state", PATHS)
@pytest.mark.parametrize("arrived_at,completed_at", [("10:30", "10:00"), ("10:00", "10:30")])
def test_late_annotations_use_latest_actual_time_and_only_later_pending_activities(state, arrived_at, completed_at):
    day = {"date": "2026-11-17", "activities": [
        {"activity_id": identity, "kind": "place", "date": "2026-11-17", "start": start, "end": start + 20}
        for identity, start in [("earlier", 510), ("source", 540), ("middle", 570),
                                ("following", 600), ("boundary", 630), ("later", 660)]]}
    events = [ProgressEvent(event_id=uuid4(), activity_id="source", kind=kind, occurred_at=at(clock))
              for kind, clock in [("arrived", arrived_at), ("completed", completed_at)]]
    events.extend(ProgressEvent(event_id=uuid4(), activity_id="middle", kind=kind, occurred_at=at("09:00"))
                  for kind in PATHS[state])
    affected = affected_activities(day, events, progress_by_activity(events), at("08:00") - timedelta(days=1))
    expected = {"following", "middle"} if state == "pending" else {"following"}
    assert {row["activity_id"] for row in affected if row["reason"] == "previous_ran_late"} == expected


@pytest.mark.parametrize(("progress", "expected"), [
    ("active", {"lunch": 25, "temple": 25, "court": 25}),
    ("skipped", {"lunch": 25}),
    ("completed", {"lunch": 25, "temple": 25, "court": 25}),
    ("none", {}),
])
def test_today_delay_projection_follows_transfers_and_skips_dwell(progress, expected):
    date = "2026-11-17"
    points = [("bao", 661, 721, 0), ("lunch", 729, 774, 8), ("temple", 778, 868, 4), ("court", 877, 1027, 9)]
    day = {"date": date, "activities": [{"date": date, "activity_id": identity, "kind": "place", "start": start, "end": end}
                                        for identity, start, end, _ in points],
           "transfers": [{"to_activity_id": identity, "estimate": {"minutes": travel}}
                         for identity, _, _, travel in points[1:]]}
    events = []
    if progress in ("active", "skipped"):
        events = [ProgressEvent(event_id=uuid4(), activity_id="bao", kind=kind, occurred_at=at(clock))
                  for kind, clock in [("arrived", "11:28"), ("started", "11:30")]]
    if progress == "skipped":
        events.append(ProgressEvent(event_id=uuid4(), activity_id="temple", kind="skipped", occurred_at=at("11:30")))
    if progress == "completed":
        events = [ProgressEvent(event_id=uuid4(), activity_id="bao", kind="completed", occurred_at=at("12:28"))]
    now = at("12:30" if progress == "completed" else "11:30")
    states = progress_by_activity(events, include_started_at=True)
    affected = affected_activities(day, events, states, now)
    assert {row["activity_id"]: row["minutes"] for row in affected if row["reason"] == "projected_late"} == expected
    assert [row["activity_id"] for row in affected_activities(day, [], {}, at("13:00")) if row["reason"] == "time_passed"] == ["bao", "lunch"]


@pytest.mark.parametrize("bad_body", [
    {"kind": "correction"}, {"kind": "arrived", "corrected_kind": "void"},
    {"occurred_at": "2026-11-17T09:00:00"}, {"expected_progress_version": True},
    {"expected_progress_version": -1}, {"expected_progress_version": "0"},
    {"kind": "correction", "corrects_event_id": str(uuid4()), "corrected_kind": "correction"},
    {"idempotency_key": ""}, {"activity_id": ""}, {"owner_ref": "other"},
])
def test_progress_request_validation(client, active_candidate, bad_body):
    candidate = active_candidate
    body = event_body(candidate.day["activities"][0]["activity_id"])
    response = client.post(f"{BASE}/{candidate.trip_id}/progress-events", headers=OWNER, json={**body, **bad_body})
    assert response.status_code == 422


def test_unknown_and_cross_trip_activities_and_corrections_are_rejected(client, active_candidate, planning_sessions):
    assert post_event(client, active_candidate, activity_id="unknown", status=422)["detail"] == "unknown_activity"
    original = post_event(client, active_candidate)
    other = generate(planning_sessions)
    confirm(client, other)
    lifecycle(client, other.trip_id, "start")
    assert post_event(client, other, kind="correction", corrects_event_id=original["event_id"], corrected_kind="skipped",
                      status=422)["detail"] == "progress_transition_invalid"


def test_all_itinerary_routes_enforce_owner(client, active_candidate):
    candidate = active_candidate
    path = f"{BASE}/{candidate.trip_id}"
    routes = [("GET", path + "/itinerary", None), ("GET", path + "/itinerary/versions/1", None),
              ("GET", path + "/progress-events", None),
              ("POST", path + "/progress-events", event_body(candidate.day["activities"][0]["activity_id"])),
              ("POST", path + "/lifecycle", {"action": "finish", "idempotency_key": "end"})]
    for method, url, body in routes:
        for headers, status in (({}, 401), ({"X-BL-Owner": "other"}, 404)):
            response = client.request(method, url, headers=headers, **({"json": body} if body is not None else {}))
            assert response.status_code == status, response.text
