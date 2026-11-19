from datetime import date, datetime, timedelta, timezone

import pytest

from bianliang.content.models import Place
from bianliang.workspace.models import FactGap, Trip
from tests.maintenance_helpers import BASE, MAINTAINER, maintainer
from tests.planning_helpers import COMMON


PATH = f"{BASE}/fact-gaps"
TARGET = date(2026, 11, 21)
FIRST = datetime(2026, 11, 19, 9, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def gaps_data(db_session):
    trips = [Trip(owner_ref=f"private-owner-{index}") for index in range(4)]
    db_session.add_all([*trips, Place(place_id="test-park", name="测试园", place_type="scenic", **COMMON)])
    db_session.flush()

    def add(trip, field, *, minute=0, **overrides):
        values = dict(object_type="place", object_id="test-park", target_date=TARGET,
                      reason="missing_fact", requirement="blocking", created_at=FIRST + timedelta(minutes=minute))
        db_session.add(FactGap(trip_id=trip.trip_id, field=field, **{**values, **overrides}))

    add(trips[0], "opening_rules", minute=4)
    add(trips[0], "opening_rules", minute=2)
    add(trips[1], "opening_rules", minute=3)
    add(trips[1], "price", minute=1)
    add(trips[1], "price", minute=1, reason="conflicting_fact")
    add(trips[1], "price", minute=1, target_date=None)
    add(trips[2], "supply", minute=3, object_id="missing-place")
    for trip in trips:
        add(trip, "opening_rules", requirement="advisory")
    add(trips[2], "opening_rules", status="resolved")
    add(trips[3], "opening_rules", status="not_applicable")
    db_session.commit()
    return trips


def test_fact_gaps_aggregate_by_all_fields_and_sort(client, maintainer, gaps_data):
    response = client.get(PATH, headers=maintainer)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [(item["field"], item["requirement"], item["affected_trips"]) for item in items] == [
        ("opening_rules", "blocking", 2), ("price", "blocking", 1), ("price", "blocking", 1),
        ("price", "blocking", 1), ("supply", "blocking", 1), ("opening_rules", "advisory", 4),
    ]
    assert items[0] == {
        "object_type": "place", "object_id": "test-park", "object_name": "测试园", "target_date": str(TARGET),
        "field": "opening_rules", "reason": "missing_fact", "requirement": "blocking", "affected_trips": 2,
        "first_seen_at": (FIRST + timedelta(minutes=2)).isoformat(),
    }
    assert items[4]["object_id"] == "missing-place" and items[4]["object_name"] is None
    assert response.json() == client.get(PATH, params={"status": "open"}, headers=maintainer).json()


@pytest.mark.parametrize("status", ["resolved", "not_applicable"])
def test_fact_gap_status_filter(client, maintainer, gaps_data, status):
    response = client.get(PATH, params={"status": status}, headers=maintainer)
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1 and items[0]["affected_trips"] == 1
    assert items[0]["field"] == "opening_rules"


def test_fact_gaps_exclude_private_identifiers(client, maintainer, gaps_data, db_session):
    trip = gaps_data[0]
    for kind, object_id in [("trip", str(trip.trip_id)), ("location_pair", "coordinates:gcj02:34.1:114.2->place:test-park")]:
        db_session.add(FactGap(trip_id=trip.trip_id, object_type=kind, object_id=object_id, field="location",
                               reason="missing_fact", requirement="advisory", input_ref="private-snapshot"))
    db_session.commit()
    response = client.get(PATH, headers=maintainer)
    assert response.status_code == 200
    items = response.json()["items"]
    assert sum(item["object_id"] is None for item in items) == 2
    for private in ("trip_id", "owner_ref", "input_ref", "job_ref", "private-owner", "private-snapshot",
                    "coordinates:", *(str(trip.trip_id) for trip in gaps_data)):
        assert private not in response.text


def test_invalid_fact_gap_status(client, maintainer):
    assert client.get(PATH, params={"status": "all"}, headers=maintainer).status_code == 422


def test_fact_gaps_require_maintainer_header(client, maintainer):
    response = client.get(PATH, headers={"X-BL-Owner": "visitor"})
    assert response.status_code == 401 and response.json() == {"detail": "maintainer_required"}


def test_fact_gaps_disabled_without_config(client, monkeypatch):
    monkeypatch.delenv("BL_MAINTAINER_TOKEN", raising=False)
    response = client.get(PATH, headers=MAINTAINER)
    assert response.status_code == 503 and response.json() == {"detail": "maintenance_disabled"}
