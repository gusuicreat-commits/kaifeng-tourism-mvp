from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from bianliang.content import models as content
from bianliang.jobs import service as jobs
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.planning.models import CandidatePlan
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from tests.itinerary_helpers import confirm
from tests.planning_helpers import DAY, enqueue, worker
from tests.s3_helpers import change, patch
from tests.test_multiday import trip_document
from tests.test_workspace import BASE, OWNER, create_trip
from tests.test_providers import providers  # noqa: F401


def lodging_body(revision=0, **kwargs):
    return {"expected_lodging_revision": revision, "kind": "hotel_candidate",
            "place": {"place_id": "start", "label": "Hotel", "coordinate_system": "unknown"},
            "quote": {"amount_minor": 40000, "unit": "room_night", "known": True},
            "provenance": {"channel": "text"}, **kwargs}


def configured_trip(client):
    trip = create_trip(client)
    patch(client, trip, [change("dates", trip_document()["dates"]["value"])])
    return trip


@pytest.mark.parametrize("kind,booked", [("hotel_candidate", False), ("user_booked", True), ("custom_location", False)])
def test_overnight_write_read_delete_and_booking_semantics(client, db_session, planning_catalog, kind, booked):
    trip = configured_trip(client)
    url = f"{BASE}/{trip['trip_id']}/overnights/{DAY}"
    response = client.put(url, headers=OWNER, json=lodging_body(kind=kind))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["lodging_revision"] == 1 and data["overnight"]["booked"] is booked
    assert data["overnight"]["kind"] == kind and data["overnight"]["revision"] == 1
    view = client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()
    assert view["lodging_revision"] == 1 and len(view["overnights"]) == 1
    stale = client.put(url, headers=OWNER, json=lodging_body())
    assert stale.status_code == 409 and stale.json()["current_revision"] == 1
    response = client.delete(url, headers=OWNER, params={"expected_lodging_revision": 1})
    assert response.status_code == 200 and response.json()["lodging_revision"] == 2
    assert client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()["overnights"] == []


@pytest.mark.parametrize("day", ["2026-11-16", "2026-11-18", "2026-11-19"])
def test_overnights_reject_outside_range_and_last_day(client, planning_catalog, day):
    trip = configured_trip(client)
    response = client.put(f"{BASE}/{trip['trip_id']}/overnights/{day}", headers=OWNER, json=lodging_body())
    assert response.status_code == 422
    assert client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()["lodging_revision"] == 0


def test_private_lodging_writes_require_owner_and_do_not_leak_other_trips(client, planning_catalog):
    trip = configured_trip(client)
    url = f"{BASE}/{trip['trip_id']}/overnights/{DAY}"
    assert client.put(url, json=lodging_body()).status_code == 401
    assert client.put(url, headers={"X-BL-Owner": "other"}, json=lodging_body()).status_code == 404


def test_commitment_references_must_match_actual_date_and_ticket(client, db_session, planning_catalog):
    trip = configured_trip(client)
    url = f"{BASE}/{trip['trip_id']}/commitments/{uuid4()}"
    body = {"expected_lodging_revision": 0, "kind": "booked_session", "item_id": "program:show1",
            "session_id": f"show:show1:{DAY}:10:00", "date": "2026-11-18", "provenance": {"channel": "text"}}
    assert client.put(url, headers=OWNER, json=body).status_code == 422
    body["date"] = str(DAY)
    response = client.put(url, headers=OWNER, json=body)
    assert response.status_code == 200 and response.json()["lodging_revision"] == 1
    assert client.delete(url, headers=OWNER, params={"expected_lodging_revision": 0}).status_code == 409
    assert client.delete(url, headers=OWNER, params={"expected_lodging_revision": 1}).json()["lodging_revision"] == 2
    ticket = {"expected_lodging_revision": 2, "kind": "held_ticket", "item_id": "place:park", "date": str(DAY),
              "ticket_product_id": "missing", "provenance": {"channel": "text"}}
    assert client.put(url, headers=OWNER, json=ticket).status_code == 422
    planning_catalog.add(content.TicketProduct, ticket_product_id="pass", name="Pass", place_id="park")
    ticket["ticket_product_id"] = "pass"
    assert client.put(url, headers=OWNER, json=ticket).json()["lodging_revision"] == 3
    assert client.put(url, headers={"X-BL-Owner": "other"}, json=ticket).status_code == 404


def test_hotel_options_use_s8_snapshot_and_selection_remains_unbooked(client, db_session, planning_catalog, providers, monkeypatch):
    from bianliang.main import app
    from bianliang.providers.api import get_providers

    monkeypatch.setattr("bianliang.workspace.lodging_api.current_date", lambda: DAY)
    trip = configured_trip(client)
    app.dependency_overrides[get_providers] = lambda: providers()
    url = f"{BASE}/{trip['trip_id']}/hotel-options"
    response = client.get(url, headers=OWNER, params={"night": str(DAY), "adults": 2, "max_price": "200"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "ok" and result["data"]["booked"] is False
    assert all(row["booked"] is False for row in result["data"]["hotels"])
    assert result["params"]["check_out"] == "2026-11-18"
    assert client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()["overnights"] == []
    choice = client.put(f"{BASE}/{trip['trip_id']}/overnights/{DAY}", headers=OWNER,
                        json=lodging_body(provider_snapshot_id=result["snapshot_id"]))
    assert choice.status_code == 200 and choice.json()["overnight"]["booked"] is False
    assert client.get(url, headers=OWNER, params={"night": "2026-11-18", "adults": 2}).status_code == 422


def test_past_hotel_night_is_rejected_before_provider_call(client, planning_catalog, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from bianliang.main import app
    from bianliang.providers.api import get_providers

    query = Mock(side_effect=AssertionError("past nights must not query hotels"))
    app.dependency_overrides[get_providers] = lambda: SimpleNamespace(
        flyai=SimpleNamespace(flyai_hotel_search=query))
    monkeypatch.setattr("bianliang.workspace.lodging_api.current_date", lambda: DAY + timedelta(days=1))
    trip = configured_trip(client)
    url = f"{BASE}/{trip['trip_id']}/hotel-options"
    response = client.get(url, headers=OWNER, params={"night": str(DAY), "adults": 2})
    assert response.status_code == 422 and response.json()["detail"] == "night_in_past"
    query.assert_not_called()
    assert client.get(url, headers={"X-BL-Owner": "other"},
                      params={"night": str(DAY), "adults": 2}).status_code == 404
    assert client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER).json()["overnights"] == []


def test_lodging_writes_invalidate_queued_jobs_and_frozen_snapshot_is_immutable(planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], trip_document())
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
        assert snapshot.lodging_revision == 0 and snapshot.lodging_snapshot["overnights"] == []
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        assert session.get(PlanningJob, job.job_id).status == "invalidated"
        trip = jobs.get_trip(session, job.trip_id, OWNER["X-BL-Owner"])
        assert not jobs.is_current_input(snapshot, trip)
        next_job = enqueue(session, [], trip_id=job.trip_id)
        frozen = session.get(PlanningInputSnapshot, next_job.input_snapshot_id)
        assert frozen.lodging_revision == 1
        assert frozen.lodging_snapshot["overnights"][0]["booked"] is False


def test_multiday_candidate_survives_confirmation_and_day_two_progress(client, db_session, planning_sessions):
    from tests.itinerary_helpers import event_body, lifecycle
    from tests.planning_helpers import PlanningCatalog

    second = DAY + timedelta(days=1)
    with planning_sessions.begin() as session:
        session.delete(session.get(content.OpeningRule, f"open:otherpark:{DAY}"))
        PlanningCatalog(session).opening("otherpark", day=second)
        job = enqueue(session, [("place:park", "must"), ("place:otherpark", "must")], trip_document())
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        job = enqueue(session, [], trip_id=job.trip_id)
    assert worker(planning_sessions).run_once()
    with planning_sessions() as session:
        candidate = session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id))
    assert len(candidate.days) == 2 and candidate.status == "confirmable"
    db_session.commit()
    result = confirm(client, candidate)
    assert len(result["itinerary_version"]["content"]["days"]) == 2
    view = client.get(f"{BASE}/{job.trip_id}/itinerary", headers=OWNER).json()
    assert len(view["days"]) == 2 and len(view["weather"]) == 2
    lifecycle(client, job.trip_id, "start")
    activity = candidate.days[1]["activities"][0]
    response = client.post(f"{BASE}/{job.trip_id}/progress-events", headers=OWNER,
                           json=event_body(activity["activity_id"], occurred_at="2026-11-18T10:00:00+08:00"))
    assert response.status_code == 201, response.text
    view = client.get(f"{BASE}/{job.trip_id}/itinerary", headers=OWNER).json()
    assert view["days"][1]["activities"][0]["progress"]["state"] == "arrived"


@pytest.mark.parametrize("mutation", ["overnight", "commitment"])
def test_lodging_or_commitment_changes_during_solve_discard_old_result(planning_database, mutation):
    from bianliang.planner.solver import solve
    from bianliang.workspace.lodging import put_commitment
    from bianliang.workspace.lodging_schemas import CommitmentWrite

    with planning_database.begin() as session:
        job = enqueue(session, [("place:park", "must")], trip_document())
        put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY, OvernightWrite(**lodging_body()))
        job = enqueue(session, [], trip_id=job.trip_id)

    def change_during_solve(problem):
        with planning_database.begin() as session:
            if mutation == "overnight":
                put_overnight(session, job.trip_id, OWNER["X-BL-Owner"], DAY,
                              OvernightWrite(**lodging_body(1, kind="user_booked")))
            else:
                put_commitment(session, job.trip_id, OWNER["X-BL-Owner"], uuid4(), CommitmentWrite(
                    expected_lodging_revision=1, kind="booked_session", item_id="program:show1",
                    session_id=f"show:show1:{DAY}:10:00", date=DAY, provenance={"channel": "text"}))
        return solve(problem)

    assert worker(planning_database, engine=change_during_solve).run_once()
    with planning_database() as session:
        assert session.get(PlanningJob, job.job_id).status == "invalidated"
        assert session.scalar(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)) is None
