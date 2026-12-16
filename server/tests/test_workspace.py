from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from bianliang.content.models import CatalogItem
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip

OWNER = {"X-BL-Owner": "workspace-owner"}
BASE = "/api/v2/trips"


def create_trip(client, body=None, headers=None):
    response = client.post(BASE, json=body if body is not None else {}, headers=headers or OWNER)
    assert response.status_code == 201, response.text
    return response.json()


def put_item(client, trip, item_id, **fields):
    response = client.put(
        f"{BASE}/{trip['trip_id']}/basket/items/{item_id}",
        json={"expected_revision": trip["basket_revision"], **fields}, headers=OWNER,
    )
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, trip):
    response = client.post(
        f"{BASE}/{trip['trip_id']}/interests/confirm",
        json={"expected_revision": trip["basket_revision"]}, headers=OWNER,
    )
    assert response.status_code == 200, response.text
    return response.json()


def read_trip(client, trip):
    response = client.get(f"{BASE}/{trip['trip_id']}", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def trip(client, imported_data):
    return create_trip(client)


@pytest.mark.parametrize("body", [{}, {"city": "kaifeng"}])
def test_create_and_read_empty_trip(client, db_session, body):
    trip = create_trip(client, body)
    assert trip == {
        "trip_id": trip["trip_id"], "city": "kaifeng", "lifecycle": "draft", "basket_revision": 0,
        "needs_interest_confirmation": True,
        "requirements": {"revision": 0, "missing_key_requirements": [
            "dates", "start_point", "end_point", "party", "budget",
        ], "open_questions": []}, "expense_revision": 0, "progress_version": 0,
        "lodging_revision": 0, "overnights": [], "commitments": [],
        "basket": {"play": {"must": [], "want": [], "backup": []}, "eat": {"must": [], "want": [], "backup": []}},
        "current_interest_snapshot": None, "open_fact_gaps": 0, "current_itinerary_version_id": None, "latest_job": None,
        "facts_resume": {"state": "none", "resolved": 0, "open_blocking": 0, "job_id": None},
    }
    stored = db_session.get(Trip, UUID(trip["trip_id"]))
    assert stored.owner_ref == OWNER["X-BL-Owner"]
    assert stored.created_at.tzinfo is not None and stored.updated_at.tzinfo is not None
    assert read_trip(client, trip) == trip


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_missing_or_blank_owner_is_unauthorized_on_every_endpoint(client, owner):
    headers = {} if owner is None else {"X-BL-Owner": owner}
    trip_id, snapshot_id = uuid4(), uuid4()
    requests = [
        ("POST", BASE, {"json": {}}),
        ("GET", f"{BASE}/{trip_id}", {}),
        ("PUT", f"{BASE}/{trip_id}/basket/items/place:p1", {"json": {"expected_revision": 0}}),
        ("DELETE", f"{BASE}/{trip_id}/basket/items/place:p1", {"params": {"expected_revision": 0}}),
        ("POST", f"{BASE}/{trip_id}/interests/confirm", {"json": {"expected_revision": 0}}),
        ("GET", f"{BASE}/{trip_id}/interests/snapshots/{snapshot_id}", {}),
    ]
    for method, path, kwargs in requests:
        response = client.request(method, path, headers=headers, **kwargs)
        assert response.status_code == 401, response.text
        assert response.json() == {"detail": "owner_required"}


def test_owner_length_and_supported_city_are_validated(client):
    trip = create_trip(client, headers={"X-BL-Owner": "a" * 128})
    assert client.get(f"{BASE}/{trip['trip_id']}", headers={"X-BL-Owner": "a" * 128}).status_code == 200
    assert client.post(BASE, json={}, headers={"X-BL-Owner": "a" * 129}).status_code == 422
    assert client.post(BASE, json={"city": "other"}, headers=OWNER).status_code == 422
    assert client.post(BASE, json={"owner_ref": "injected"}, headers=OWNER).status_code == 422


@pytest.mark.parametrize("missing", [False, True])
def test_other_owner_and_nonexistent_trips_are_indistinguishable(client, trip, db_session, missing):
    trip_id = uuid4() if missing else trip["trip_id"]
    headers = {"X-BL-Owner": "someone-else"}
    requests = [
        ("GET", f"{BASE}/{trip_id}", {}),
        ("PUT", f"{BASE}/{trip_id}/basket/items/place:p1", {"json": {"expected_revision": 0}}),
        ("DELETE", f"{BASE}/{trip_id}/basket/items/place:p1", {"params": {"expected_revision": 0}}),
        ("POST", f"{BASE}/{trip_id}/interests/confirm", {"json": {"expected_revision": 0}}),
        ("GET", f"{BASE}/{trip_id}/interests/snapshots/{uuid4()}", {}),
    ]
    for method, path, kwargs in requests:
        response = client.request(method, path, headers=headers, **kwargs)
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "trip_not_found"}
    assert read_trip(client, trip) == trip
    assert db_session.scalar(select(func.count()).select_from(BasketItem)) == 0


def test_catalog_types_determine_groups_and_default_to_want(client, trip, db_session):
    for item_id in ("place:p1", "program:pr1", "food:f1", "vendor:v1"):
        trip = put_item(client, trip, item_id)
    for group, ids, label in (
        ("play", ["place:p1", "program:pr1"], "想去"), ("eat", ["food:f1", "vendor:v1"], "想吃"),
    ):
        assert [item["item_id"] for item in trip["basket"][group]["want"]] == ids
        for item in trip["basket"][group]["want"]:
            assert item["priority"] == "want" and item["priority_label"] == label
            assert item["rank"] is None and item["note"] is None and item["expression"] == {}
            assert item["added_revision"] == item["updated_revision"]
    assert trip["basket_revision"] == 4
    assert db_session.get(CatalogItem, "place:p1").publish_status == "published"


@pytest.mark.parametrize(("group", "item_id", "must_label"), [("play", "place:p1", "必去"), ("eat", "food:f1", "必吃")])
def test_priority_labels_and_backup_promotion(client, trip, group, item_id, must_label):
    trip = put_item(client, trip, item_id, priority="backup", rank=1)
    assert trip["basket"][group]["backup"][0]["priority_label"] == "候补"
    trip = put_item(client, trip, item_id, priority="must")
    assert trip["basket"][group]["backup"] == []
    assert trip["basket"][group]["must"][0]["priority_label"] == must_label
    assert trip["basket"][group]["must"][0]["rank"] is None
    result = confirm(client, trip)
    assert result["snapshot"]["participating_groups"] == [group]
    assert result["snapshot"]["entries"][0]["priority"] == "must"


@pytest.mark.parametrize("fields", [
    {"interest_group": "eat"}, {"priority": "adopted"}, {"priority": None},
    {"rank": 0}, {"rank": -1}, {"rank": True}, {"rank": "1"},
    {"expected_revision": -1}, {"expected_revision": True}, {"expected_revision": "0"},
    {"expression": None}, {"expression": {"channel": "auto"}}, {"expression": {"extra": "injected"}},
    {"note": 123}, {"removed_at": "2026-11-17T00:00:00Z"},
])
def test_invalid_basket_inputs_do_not_write(client, trip, db_session, fields):
    response = client.put(
        f"{BASE}/{trip['trip_id']}/basket/items/place:p1",
        json={"expected_revision": 0, **fields}, headers=OWNER,
    )
    assert response.status_code == 422, response.text
    assert read_trip(client, trip) == trip
    assert db_session.scalar(select(func.count()).select_from(BasketItem)) == 0


def test_expected_revision_is_required_on_all_mutations(client, trip):
    path = f"{BASE}/{trip['trip_id']}"
    assert client.put(path + "/basket/items/place:p1", json={}, headers=OWNER).status_code == 422
    assert client.delete(path + "/basket/items/place:p1", headers=OWNER).status_code == 422
    assert client.delete(path + "/basket/items/place:p1?expected_revision=-1", headers=OWNER).status_code == 422
    assert client.post(path + "/interests/confirm", json={}, headers=OWNER).status_code == 422
    assert read_trip(client, trip) == trip


def test_partial_updates_revision_tracking_and_explicit_clearing(client, trip):
    trip = put_item(client, trip, "place:p1", rank=2, note="先看节目", expression={"channel": "text", "quote": "想去这里"})
    trip = put_item(client, trip, "place:p1", note="改为傍晚", expression={"channel": "voice", "quote": "傍晚去"})
    item = trip["basket"]["play"]["want"][0]
    assert item["rank"] == 2 and item["note"] == "改为傍晚"
    assert item["expression"] == {"channel": "voice", "quote": "傍晚去"}
    assert item["added_revision"] == 1 and item["updated_revision"] == trip["basket_revision"] == 2
    trip = put_item(client, trip, "place:p1", priority="must")
    assert trip["basket"]["play"]["must"][0]["rank"] is None
    trip = put_item(client, trip, "place:p1", priority="want", rank=1)
    assert trip["basket_revision"] == 4 and trip["basket"]["play"]["want"][0]["rank"] == 1
    assert put_item(client, trip, "place:p1") == trip
    assert put_item(client, trip, "place:p1", priority="want") == trip
    trip = put_item(client, trip, "place:p1", rank=None, note=None, expression={})
    item = trip["basket"]["play"]["want"][0]
    assert item["rank"] is None and item["note"] is None and item["expression"] == {}
    assert item["added_revision"] == 1 and item["updated_revision"] == trip["basket_revision"] == 5



def test_note_timing_is_offered_until_the_item_has_its_own_timing(client, trip):
    trip = put_item(client, trip, "food:f1", note="我想早上吃这个")
    item = trip["basket"]["eat"]["want"][0]
    assert item["note_timing"] == {"timing": {"start": "08:00", "end": "12:00", "time_label": "早上"}, "quote": "早上"}
    assert item["expression"] == {}
    trip = put_item(client, trip, "food:f1", expression={"timing": item["note_timing"]["timing"],
                                                         "timing_quote": item["note_timing"]["quote"]})
    item = trip["basket"]["eat"]["want"][0]
    assert "note_timing" not in item and item["expression"]["timing"]["time_label"] == "早上"
    trip = put_item(client, trip, "place:p1", note="要排队也想去")
    assert "note_timing" not in trip["basket"]["play"]["want"][0]
    snapshot = confirm(client, trip)["snapshot"]
    assert [entry["expression"] for entry in snapshot["entries"] if entry["item_id"] == "food:f1"] == [
        {"timing": {"start": "08:00", "end": "12:00", "time_label": "早上"}, "timing_quote": "早上"}]


def test_accepting_note_timing_rechecks_it_against_current_note_and_dates(client, trip):
    from tests.s3_helpers import change, patch

    patch(client, trip, [change("dates", {"start_date": "2026-11-17", "end_date": "2026-11-19"})])
    trip = put_item(client, read_trip(client, trip), "food:f1", note="周三晚上去")
    shown = trip["basket"]["eat"]["want"][0]["note_timing"]
    assert shown == {"timing": {"date": "2026-11-18", "date_label": "周三", "start": "18:00", "end": "22:00",
                                "time_label": "晚上"}, "quote": "周三晚上"}
    stale = {"timing": shown["timing"], "timing_quote": shown["quote"]}
    patch(client, trip, [change("dates", {"start_date": "2026-11-24", "end_date": "2026-11-26"})])
    trip = read_trip(client, trip)
    response = client.put(f"{BASE}/{trip['trip_id']}/basket/items/food:f1", headers=OWNER, json={
        "expected_revision": trip["basket_revision"], "expression": stale, "from_note": True})
    assert response.status_code == 409 and response.json()["detail"] == "note_timing_changed"
    shown = trip["basket"]["eat"]["want"][0]["note_timing"]
    assert shown["timing"]["date"] == "2026-11-25"
    for fields in ({"expression": stale}, {"expression": {"timing": shown["timing"], "timing_quote": "周三晚上去"}},
                   {"expression": {"timing": shown["timing"], "timing_quote": shown["quote"]}, "note": "随便"}):
        response = client.put(f"{BASE}/{trip['trip_id']}/basket/items/food:f1", headers=OWNER, json={
            "expected_revision": trip["basket_revision"], "from_note": True, **fields})
        assert response.status_code == 409, fields
    trip = put_item(client, trip, "food:f1", expression={"timing": shown["timing"], "timing_quote": shown["quote"]},
                    from_note=True)
    assert trip["basket"]["eat"]["want"][0]["expression"]["timing"]["date"] == "2026-11-25"

def test_sorting_allows_ties_and_leaves_unset_ranks_unset(client, trip):
    for item_id, rank in (("place:p1", None), ("program:pr1", 1), ("place:night", 1), ("program:pr2", 2), ("place:orphan", None)):
        trip = put_item(client, trip, item_id, rank=rank)
    rows = trip["basket"]["play"]["want"]
    assert [row["item_id"] for row in rows] == ["program:pr1", "place:night", "program:pr2", "place:p1", "place:orphan"]
    assert [row["rank"] for row in rows] == [1, 1, 2, None, None]
    trip = put_item(client, trip, "place:p1", priority="must", rank=1)
    trip = put_item(client, trip, "food:f1", rank=1)
    assert trip["basket"]["play"]["must"][0]["rank"] == trip["basket"]["eat"]["want"][0]["rank"] == 1
    assert [row["item_id"] for row in trip["basket"]["play"]["want"]] == ["program:pr1", "place:night", "program:pr2", "place:orphan"]


@pytest.mark.parametrize("status", ["draft", "withdrawn", "missing"])
def test_unavailable_catalog_items_cannot_be_added(client, trip, db_session, status):
    item_id = "place:missing" if status == "missing" else "place:p1"
    if status != "missing":
        db_session.execute(update(CatalogItem).where(CatalogItem.item_id == item_id).values(publish_status=status))
        db_session.commit()
    response = client.put(
        f"{BASE}/{trip['trip_id']}/basket/items/{item_id}", json={"expected_revision": 0}, headers=OWNER,
    )
    assert response.status_code == 422 and response.json() == {"detail": "catalog_item_unavailable"}
    assert read_trip(client, trip) == trip
    assert db_session.scalar(select(func.count()).select_from(BasketItem)) == 0


def test_withdrawn_existing_item_can_still_be_reviewed_and_removed(client, trip, db_session):
    trip = put_item(client, trip, "place:p1")
    db_session.execute(update(CatalogItem).where(CatalogItem.item_id == "place:p1").values(publish_status="withdrawn"))
    db_session.commit()
    trip = put_item(client, trip, "place:p1", note="待重新核对")
    assert trip["basket"]["play"]["want"][0]["note"] == "待重新核对"
    response = client.delete(
        f"{BASE}/{trip['trip_id']}/basket/items/place:p1", params={"expected_revision": 2}, headers=OWNER,
    )
    assert response.status_code == 200 and response.json()["basket"]["play"]["want"] == []


@pytest.mark.parametrize("action", ["add", "edit", "delete", "confirm"])
def test_stale_revision_conflicts_without_writing(client, trip, db_session, action):
    trip = put_item(client, trip, "place:p1", rank=1, note="保留")
    before = confirm(client, trip)["trip"]
    path = f"{BASE}/{trip['trip_id']}"
    if action == "delete":
        response = client.delete(path + "/basket/items/place:p1", params={"expected_revision": 0}, headers=OWNER)
    elif action == "confirm":
        response = client.post(path + "/interests/confirm", json={"expected_revision": 0}, headers=OWNER)
    else:
        item_id = "food:f1" if action == "add" else "place:p1"
        response = client.put(path + f"/basket/items/{item_id}", json={"expected_revision": 0, "priority": "backup"}, headers=OWNER)
    assert response.status_code == 409
    assert response.json() == {"detail": "revision_conflict", "current_revision": 1}
    assert read_trip(client, trip) == before
    assert db_session.scalar(select(func.count()).select_from(BasketItem)) == 1
    assert db_session.scalar(select(func.count()).select_from(InterestSnapshot)) == 1


def test_deleting_item_not_in_basket_is_404_without_revision_change(client, trip):
    response = client.delete(
        f"{BASE}/{trip['trip_id']}/basket/items/place:p1", params={"expected_revision": 0}, headers=OWNER,
    )
    assert response.status_code == 404 and response.json() == {"detail": "basket_item_not_found"}
    assert read_trip(client, trip) == trip


def test_soft_delete_readd_and_catalog_changes_preserve_historical_snapshot(client, trip, db_session):
    trip = put_item(client, trip, "place:p1", priority="must", rank=1, expression={"channel": "card"})
    result = confirm(client, trip)
    snapshot, trip = result["snapshot"], result["trip"]
    first_row = db_session.scalar(select(BasketItem))
    first_id = first_row.basket_item_id
    db_session.execute(update(CatalogItem).where(CatalogItem.item_id == "place:p1").values(title="更新后的标题"))
    response = client.delete(
        f"{BASE}/{trip['trip_id']}/basket/items/place:p1", params={"expected_revision": 1}, headers=OWNER,
    )
    assert response.status_code == 200, response.text
    trip = response.json()
    assert trip["basket_revision"] == 2 and trip["basket"]["play"]["must"] == []
    assert trip["needs_interest_confirmation"] is True
    db_session.refresh(first_row)
    assert first_row.removed_at is not None and first_row.removed_revision == first_row.updated_revision == 2
    history_path = f"{BASE}/{trip['trip_id']}/interests/snapshots/{snapshot['snapshot_id']}"
    assert client.get(history_path, headers=OWNER).json() == snapshot
    trip = put_item(client, trip, "place:p1", expression={"channel": "voice", "quote": "再加入"})
    rows = list(db_session.scalars(select(BasketItem).order_by(BasketItem.added_revision)))
    assert len(rows) == 2 and rows[0].basket_item_id == first_id and rows[1].basket_item_id != first_id
    assert rows[1].removed_at is None and rows[1].added_revision == rows[1].updated_revision == 3
    assert trip["basket"]["play"]["want"][0]["title"] == "更新后的标题"
    assert snapshot["entries"][0] == {
        "item_id": "place:p1", "item_type": "place", "interest_group": "play", "priority": "must",
        "rank": 1, "title": "测试园", "expression": {"channel": "card"},
    }
    newer = confirm(client, trip)["snapshot"]
    assert newer["snapshot_id"] != snapshot["snapshot_id"]
    assert client.get(history_path, headers=OWNER).json() == snapshot
    assert newer["entries"][0]["title"] == "更新后的标题"


@pytest.mark.parametrize("backup_only", [False, True])
def test_empty_or_only_backup_interests_cannot_be_confirmed(client, trip, db_session, backup_only):
    if backup_only:
        for item_id in ("place:p1", "food:f1"):
            trip = put_item(client, trip, item_id, priority="backup")
    response = client.post(
        f"{BASE}/{trip['trip_id']}/interests/confirm", json={"expected_revision": trip["basket_revision"]}, headers=OWNER,
    )
    assert response.status_code == 422 and response.json() == {"detail": "no_participating_interests"}
    assert db_session.scalar(select(func.count()).select_from(InterestSnapshot)) == 0
    assert read_trip(client, trip) == trip


def test_eat_only_confirmation_is_idempotent_includes_backups_and_tracks_later_changes(client, trip, db_session):
    trip = put_item(client, trip, "place:p1", priority="backup")
    trip = put_item(client, trip, "food:f1", rank=1)
    result = confirm(client, trip)
    assert confirm(client, trip) == result
    snapshot, confirmed = result["snapshot"], result["trip"]
    assert snapshot["participating_groups"] == ["eat"]
    assert {entry["priority"] for entry in snapshot["entries"]} == {"backup", "want"}
    assert confirmed["basket_revision"] == snapshot["basket_revision"] == 2
    assert confirmed["needs_interest_confirmation"] is False
    assert confirmed["current_interest_snapshot"] == {key: snapshot[key] for key in ("snapshot_id", "basket_revision", "created_at")}
    assert confirmed["lifecycle"] == "draft" and confirmed["current_itinerary_version_id"] is None
    assert db_session.scalar(select(func.count()).select_from(InterestSnapshot)) == 1
    changed = put_item(client, confirmed, "food:f1", note="饭后吃")
    assert changed["needs_interest_confirmation"] is True
    assert changed["current_interest_snapshot"] == confirmed["current_interest_snapshot"]
    assert changed["current_itinerary_version_id"] is None


def test_both_groups_participate_and_snapshot_lookup_is_scoped_to_trip(client, trip):
    trip = put_item(client, trip, "place:p1", priority="must")
    trip = put_item(client, trip, "food:f1")
    snapshot = confirm(client, trip)["snapshot"]
    assert snapshot["participating_groups"] == ["play", "eat"]
    another = create_trip(client)
    response = client.get(f"{BASE}/{another['trip_id']}/interests/snapshots/{snapshot['snapshot_id']}", headers=OWNER)
    assert response.status_code == 404 and response.json() == {"detail": "snapshot_not_found"}
    response = client.get(f"{BASE}/{trip['trip_id']}/interests/snapshots/{uuid4()}", headers=OWNER)
    assert response.status_code == 404 and response.json() == {"detail": "snapshot_not_found"}
    response = client.get(
        f"{BASE}/{trip['trip_id']}/interests/snapshots/{snapshot['snapshot_id']}", headers={"X-BL-Owner": "other"},
    )
    assert response.status_code == 404 and response.json() == {"detail": "trip_not_found"}


@pytest.mark.parametrize("statement", [
    "UPDATE interest_snapshots SET entries='[]'::jsonb WHERE snapshot_id=:snapshot_id",
    "DELETE FROM interest_snapshots WHERE snapshot_id=:snapshot_id",
])
def test_database_trigger_rejects_snapshot_mutation(client, trip, db_session, statement):
    trip = put_item(client, trip, "place:p1")
    snapshot = confirm(client, trip)["snapshot"]
    with pytest.raises(IntegrityError, match="immutable"), db_session.begin_nested():
        db_session.execute(text(statement), {"snapshot_id": UUID(snapshot["snapshot_id"])})
    response = client.get(f"{BASE}/{trip['trip_id']}/interests/snapshots/{snapshot['snapshot_id']}", headers=OWNER)
    assert response.status_code == 200 and response.json() == snapshot


@pytest.mark.parametrize("values", [
    {"interest_group": "other"}, {"priority": "adopted"}, {"rank": 0}, {"added_revision": 0},
    {"updated_revision": 0}, {"removed_revision": 1}, {"removed_at": "2026-11-17T00:00:00+00:00"},
])
def test_database_enforces_basket_domains(client, trip, db_session, values):
    put_item(client, trip, "place:p1")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(update(BasketItem).values(**values))


def test_database_enforces_active_item_and_snapshot_revision_uniqueness(client, trip, db_session):
    trip = put_item(client, trip, "place:p1")
    snapshot = confirm(client, trip)["snapshot"]
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.add(BasketItem(
            trip_id=UUID(trip["trip_id"]), item_id="place:p1", interest_group="play", priority="want",
            added_revision=1, updated_revision=1,
        ))
        db_session.flush()
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.add(InterestSnapshot(
            trip_id=UUID(trip["trip_id"]), basket_revision=1, entries=snapshot["entries"], participating_groups=["play"],
        ))
        db_session.flush()
