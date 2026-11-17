from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from bianliang.content.models import CatalogItem, Place
from bianliang.db import get_session
from bianliang.main import app
from bianliang.workspace import schemas, service
from bianliang.workspace.models import BasketItem, InterestSnapshot, Trip
from tests.conftest import run_command
from tests.test_workspace import BASE, OWNER


@pytest.fixture
def concurrent_workspace(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        engine = create_engine(url)
        sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            with sessions.begin() as session:
                session.add(Place(
                    place_id="concurrent-place", name="Concurrency fixture", place_type="scenic",
                    planning_status="reference", validation_status="unverified", rights_status="internal_only", business_status="active",
                ))
                session.flush()
                for item_id in ("first", "second"):
                    session.add(CatalogItem(item_id=item_id, item_type="place", place_id="concurrent-place", title=item_id))
                trip = service.create_trip(session, OWNER["X-BL-Owner"], "kaifeng")
            yield sessions, trip.trip_id
        finally:
            engine.dispose()


def concurrent_requests(sessions, requests):
    barrier, guard = Barrier(2), Lock()
    backend_pids = []

    def request_session():
        with sessions() as session:
            pid = session.scalar(text("SELECT pg_backend_pid()"))
            with guard:
                backend_pids.append(pid)
            barrier.wait(timeout=10)
            yield session

    app.dependency_overrides[get_session] = request_session
    try:
        with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(client.request, method, path, headers=OWNER, json=body) for method, path, body in requests]
            responses = [future.result(timeout=20) for future in futures]
    finally:
        app.dependency_overrides.clear()
    assert len(backend_pids) == len(set(backend_pids)) == 2
    return responses


@pytest.mark.parametrize("same_item", [False, True])
def test_two_connections_with_same_revision_allow_exactly_one_basket_write(concurrent_workspace, same_item):
    sessions, trip_id = concurrent_workspace
    item_ids = ["first", "first" if same_item else "second"]
    responses = concurrent_requests(sessions, [
        ("PUT", f"{BASE}/{trip_id}/basket/items/{item_id}", {"expected_revision": 0}) for item_id in item_ids
    ])
    assert sorted(response.status_code for response in responses) == [200, 409]
    loser = next(response for response in responses if response.status_code == 409)
    assert loser.json() == {"detail": "revision_conflict", "current_revision": 1}
    with sessions() as session:
        assert session.get(Trip, trip_id).basket_revision == 1
        assert session.scalar(select(func.count()).select_from(BasketItem)) == 1
        item = session.scalar(select(BasketItem))
        assert item.added_revision == item.updated_revision == 1
        assert session.scalar(select(func.count()).select_from(InterestSnapshot)) == 0


def test_concurrent_interest_confirmation_reuses_single_snapshot(concurrent_workspace):
    sessions, trip_id = concurrent_workspace
    with sessions.begin() as session:
        service.put_item(session, trip_id, OWNER["X-BL-Owner"], "first", schemas.BasketItemWrite(expected_revision=0))
    responses = concurrent_requests(sessions, [
        ("POST", f"{BASE}/{trip_id}/interests/confirm", {"expected_revision": 1}) for _ in range(2)
    ])
    assert [response.status_code for response in responses] == [200, 200]
    snapshot_ids = {response.json()["snapshot"]["snapshot_id"] for response in responses}
    assert len(snapshot_ids) == 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(InterestSnapshot)) == 1
        trip = session.get(Trip, trip_id)
        assert str(trip.current_interest_snapshot_id) in snapshot_ids
        assert trip.basket_revision == 1 and trip.current_itinerary_version_id is None
