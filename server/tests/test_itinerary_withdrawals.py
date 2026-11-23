import pytest

from bianliang.content.models import ShowSession
from bianliang.itinerary.view import current_time
from bianliang.main import app
from tests.itinerary_helpers import BASE, confirm, confirmed_candidate, generate, lifecycle, post_event, s6_candidate
from tests.maintenance_helpers import import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, at
from tests.test_workspace import OWNER

SHOW_ID = f"show:show1:{DAY}:10:00"


@pytest.fixture(autouse=True)
def itinerary_clock(client):
    app.dependency_overrides[current_time] = lambda: at("08:00")


def itinerary(client, candidate, suffix=""):
    response = client.get(f"{BASE}/{candidate.trip_id}/itinerary{suffix}", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def withdraw(client, kind, identity):
    changes = import_records(client, kind, [{"object_id": identity, "operation": "withdraw", "base_revision": 1, "payload": {}}])
    publish(client, validate(client, changes))


def show_activity(candidate):
    return next(row for row in candidate.day["activities"] if row["item_id"] == "program:show1")


@pytest.mark.parametrize("status", ["withdrawn", "cancelled", "superseded"])
def test_unavailable_show_in_confirmed_itinerary_is_flagged(client, confirmed_candidate, maintainer, db_session, status):
    candidate = confirmed_candidate
    activity = show_activity(candidate)
    if status == "withdrawn":
        withdraw(client, "show_session", SHOW_ID)
    else:
        db_session.get(ShowSession, SHOW_ID).business_status = status
        db_session.commit()

    current = itinerary(client, candidate)
    assert activity["activity_id"] in {row["activity_id"] for row in current["day"]}
    assert current["affected"] == [{"activity_id": activity["activity_id"], "reason": "session_withdrawn"}]


@pytest.mark.parametrize("event", ["arrived", "started", "completed", "skipped"])
def test_withdrawn_show_with_recorded_progress_has_no_withdrawal_mark(client, confirmed_candidate, maintainer, event):
    candidate = confirmed_candidate
    activity = show_activity(candidate)
    lifecycle(client, candidate.trip_id, "start")
    post_event(client, candidate, activity["activity_id"], event, occurred_at=at("10:30").isoformat())
    withdraw(client, "show_session", SHOW_ID)

    assert all(mark["reason"] != "session_withdrawn" for mark in itinerary(client, candidate)["affected"])


@pytest.mark.parametrize(("selections", "withdrawn_item"), [
    (["place:park"], "place:park"),
    (["food:cake"], "food:cake"),
    (["food:cake"], None),
])
def test_withdrawn_catalog_item_marks_activity(client, planning_sessions, maintainer, selections, withdrawn_item):
    candidate = generate(planning_sessions, selections=[(item, "must") for item in selections])
    confirm(client, candidate)
    activity = next(row for row in candidate.day["activities"] if row["item_id"] == selections[0])
    if withdrawn_item is None:
        withdrawn_item = f"vendor:{activity['selected_vendor']['vendor_id']}"
    withdraw(client, "catalog_item", withdrawn_item)

    assert itinerary(client, candidate)["affected"] == [{"activity_id": activity["activity_id"], "reason": "item_withdrawn"}]


def test_itinerary_with_published_facts_adds_no_marks(client, confirmed_candidate):
    assert itinerary(client, confirmed_candidate)["affected"] == []


def test_withdrawal_marks_apply_only_to_current_version(client, confirmed_candidate, planning_sessions, maintainer):
    candidate = confirmed_candidate
    first = itinerary(client, candidate)
    replacement = generate(planning_sessions, trip_id=candidate.trip_id)
    confirm(client, replacement, base=first["itinerary_version_id"])
    withdraw(client, "show_session", SHOW_ID)

    assert itinerary(client, candidate, "/versions/1")["affected"] == first["affected"]
    assert itinerary(client, replacement)["affected"] == [
        {"activity_id": show_activity(replacement)["activity_id"], "reason": "session_withdrawn"},
    ]
