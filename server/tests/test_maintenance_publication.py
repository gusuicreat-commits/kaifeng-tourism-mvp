from uuid import UUID

import pytest
from sqlalchemy import func, select

from bianliang.content import models as m
from bianliang.content.maintenance.models import ContentChangeSet
from bianliang.content.maintenance.records import historical_revision, identity, snapshot
from tests.itinerary_helpers import confirm_body, generate
from tests.maintenance_helpers import BASE, MAINTAINER, fact, import_batch, import_records, maintainer, publish, validate
from tests.test_workspace import OWNER


def test_create_update_withdraw_have_revisions_and_history(client, planning_catalog, maintainer, db_session):
    first = publish(client, validate(client, import_records(client, "place", [fact(
        place_id="new", name="New", place_type="scenic", coordinate_system="unknown", latitude=None, longitude=None)])))
    row = db_session.get(m.Place, "new")
    assert row.revision == 1 and row.latitude is None and row.suggested_stay_min is None
    assert db_session.get(m.CatalogItem, "place:new").publish_status == "published"
    body = {**snapshot(row), "name": "Renamed", "operation": "update", "base_revision": 1, "source_ids": ["planning-fixture"]}
    second = publish(client, validate(client, import_records(client, "place", [body])))
    assert db_session.get(m.Place, "new").revision == 2
    third = publish(client, validate(client, import_records(client, "place", [{
        "object_id": "new", "operation": "withdraw", "base_revision": 2, "payload": {}}])))
    assert db_session.get(m.Place, "new").revision == 3
    assert db_session.get(m.Place, "new").publish_status == "withdrawn"
    assert client.get("/api/v2/catalog/place:new").status_code == 404
    assert "place:new" not in {item["item_id"] for item in client.get("/api/v2/catalog").json()["items"]}
    histories = list(db_session.scalars(select(m.ContentRevision).where(m.ContentRevision.object_type == "place", m.ContentRevision.object_id == "new")
                                       .order_by(m.ContentRevision.revision)))
    assert [row.revision for row in histories] == [1, 2, 3]
    assert all(row.origin == "maintenance" for row in histories)
    assert histories[0].before_snapshot is None
    assert histories[1].before_snapshot["name"] == "New" and histories[1].snapshot["name"] == "Renamed"
    assert histories[2].before_snapshot["publish_status"] == "published" and histories[2].snapshot["publish_status"] == "withdrawn"
    assert [str(row.change_set_id) for row in histories] == [first["change_set_id"], second["change_set_id"], third["change_set_id"]]
    assert historical_revision(db_session, "place", "new", 1)["name"] == "New"
    detail = client.get(f"{BASE}/change-sets/{second['change_set_id']}", headers=MAINTAINER).json()
    assert detail["changes"][0]["diff"]["name"] == {"before": "New", "after": "Renamed"}
    assert len(client.get(f"{BASE}/change-sets", headers=MAINTAINER).json()["items"]) == 3


def test_revision_conflict_rolls_back_entire_publication(client, planning_catalog, maintainer, db_session):
    stale = import_batch(client, [("place", [
        {**snapshot(db_session.get(m.Place, "park")), "name": "Stale", "operation": "update", "base_revision": 1},
        fact(place_id="must-not-exist", name="No", place_type="scenic"),
    ])])
    validate(client, stale)
    fresh = import_records(client, "place", [{**snapshot(db_session.get(m.Place, "park")), "name": "Current",
                                             "operation": "update", "base_revision": 1}])
    publish(client, validate(client, fresh))
    before_count = db_session.scalar(select(func.count()).select_from(m.ContentRevision))
    error = publish(client, stale, status=409)
    assert error == {"detail": "revision_conflict", "objects": [{"object_type": "place", "object_id": "park", "base_revision": 1, "current_revision": 2}]}
    assert db_session.get(m.Place, "must-not-exist") is None
    assert db_session.get(m.Place, "park").name == "Current"
    assert db_session.scalar(select(func.count()).select_from(m.ContentRevision)) == before_count
    assert db_session.get(ContentChangeSet, UUID(stale["change_set_id"])).status == "validated"


def test_publish_revalidates_references_after_validation(client, planning_catalog, maintainer, db_session):
    draft = import_records(client, "food", [fact(food_id="food-new", name="Food")])
    validate(client, draft)
    publish(client, validate(client, import_records(client, "source", [{
        "object_id": "planning-fixture", "operation": "withdraw", "base_revision": 1, "payload": {}}])))
    assert publish(client, draft, status=409)["detail"] == "publication_validation_failed"
    assert db_session.get(m.Food, "food-new") is None


def test_withdraw_keeps_old_candidate_facts_and_prevents_confirmation(client, planning_sessions, maintainer, db_session):
    candidate = generate(planning_sessions, selections=[("place:park", "must")])
    db_session.commit()
    old = client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER).json()
    publish(client, validate(client, import_records(client, "place", [{
        "object_id": "park", "operation": "withdraw", "base_revision": 1, "payload": {}}])))
    current = client.get(f"/api/v2/candidates/{candidate.candidate_id}", headers=OWNER).json()
    assert current["day"] == old["day"]
    assert historical_revision(db_session, "place", "park", 1)["publish_status"] == "published"
    assert client.get("/api/v2/catalog/place:park").status_code == 404
    response = client.post(f"/api/v2/trips/{candidate.trip_id}/itinerary/confirm", headers=OWNER, json=confirm_body(candidate))
    assert response.status_code == 409 and response.json()["detail"] == "facts_changed"


@pytest.mark.parametrize("kind,create", [
    ("food_supply", fact(supply_id="new", food_id="cake", vendor_id="vendor1")),
    ("ticket_product", fact(ticket_product_id="new", name="Ticket", place_id="park")),
    ("price_rule", fact(price_rule_id="new", object_type="place", object_id="park", amount_minor=200, currency="CNY", unit="person")),
    ("place_entrance", fact(entrance_id="new", place_id="park", entrance_place_id="start")),
    ("vendor", fact(vendor_id="new", place_id="restaurant1")),
    ("catalog_item", {"item_id": "new", "item_type": "place", "place_id": "park", "title": "Another catalog item", "source_ids": ["planning-fixture"]}),
])
def test_other_object_types_publish_without_changing_unknowns(client, planning_catalog, maintainer, kind, create):
    published = publish(client, validate(client, import_records(client, kind, [create])))
    assert published["status"] == "published"
    change = published["changes"][0]
    assert change["validation"]["errors"] == []


def test_composite_ticket_coverage_can_update_and_withdraw(client, planning_catalog, maintainer, db_session):
    coverage = {"ticket_product_id": "ticket", "covered_type": "program", "covered_id": "show1", "source_ids": ["planning-fixture"]}
    publish(client, validate(client, import_batch(client, [
        ("ticket_coverage", [coverage]), ("ticket_product", [fact(ticket_product_id="ticket", name="Ticket")])
    ])))
    row = db_session.get(m.TicketCoverage, ("ticket", "program", "show1"))
    assert row.revision == 1
    update = {**snapshot(row), "source_ids": ["planning-fixture"], "operation": "update", "base_revision": 1}
    publish(client, validate(client, import_records(client, "ticket_coverage", [update])))
    assert row.revision == 2
    publish(client, validate(client, import_records(client, "ticket_coverage", [{
        "object_id": identity("ticket_coverage", coverage), "operation": "withdraw", "base_revision": 2, "payload": {}}])))
    assert row.revision == 3 and row.publish_status == "withdrawn"


@pytest.mark.parametrize("retire_title", ["老河大夜市（河大西门夜市）", "老河大夜市(河大西门夜市)"])
def test_parentheses_duplicates_and_merge_are_explicit_draft_then_publication(client, planning_catalog, maintainer, db_session, retire_title):
    planning_catalog.place("night-one", "night_visit")
    planning_catalog.place("night-two", "night_visit")
    for key, title in (("night-one", "老河大夜市"), ("night-two", retire_title)):
        db_session.get(m.Place, key).name = title
        db_session.get(m.CatalogItem, "place:" + key).title = title
    db_session.commit()
    groups = client.get(f"{BASE}/possible-duplicates", headers=MAINTAINER).json()["items"]
    assert any({row["item_id"] for row in group["items"]} == {"place:night-one", "place:night-two"} for group in groups)
    response = client.post(f"{BASE}/merge", headers=MAINTAINER,
                           json={"keep": "place:night-one", "retire": ["place:night-two"], "note": "Same physical market"})
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["status"] == "draft" and db_session.get(m.Place, "night-two").publish_status == "published"
    publish(client, validate(client, draft))
    assert db_session.get(m.Place, "night-two").superseded_by == "night-one"
    assert db_session.get(m.Place, "night-two").publish_status == "withdrawn"
    assert db_session.get(m.CatalogItem, "place:night-two").publish_status == "withdrawn"
    assert db_session.get(m.Place, "night-one").publish_status == "published"
