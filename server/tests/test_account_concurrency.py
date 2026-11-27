from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier, Event

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, select

from bianliang.accounts.models import Account, AssistantUsage
from bianliang.accounts.security import password_hash
from bianliang.assistant.client import ScriptedModelClient
from bianliang.db import get_session
from bianliang.main import create_app
from bianliang.workflow.api import get_model_client
from tests.test_accounts import AUTH, CREDENTIALS, HEADERS, LIST, MESSAGES, ORIGIN
from tests.test_workspace import BASE


@pytest.fixture
def concurrent_app(planning_database, monkeypatch):
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "0")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", ORIGIN)
    app = create_app()

    def database():
        with planning_database() as session:
            yield session

    app.dependency_overrides[get_session] = database
    return app, planning_database


def test_login_waits_for_inflight_guest_creation(concurrent_app):
    app, sessions = concurrent_app
    with sessions.begin() as session:
        session.add(Account(email=CREDENTIALS["email"], password_hash=password_hash(CREDENTIALS["password"]),
                            verified_at=datetime.now(UTC), agreement_version="v1"))
    inserted, claim_started = Event(), Event()

    def hold_insert(conn, cursor, statement, params, context, many):
        if statement.startswith("INSERT INTO trips"):
            inserted.set()
            assert claim_started.wait(10)

    def observe_claim(conn, cursor, statement, params, context, many):
        if statement.startswith("DELETE FROM guest_identities"):
            claim_started.set()

    engine = sessions.kw["bind"]
    event.listen(engine, "after_cursor_execute", hold_insert)
    event.listen(engine, "before_cursor_execute", observe_claim)
    try:
        with TestClient(app, headers=HEADERS) as trip_tab, TestClient(app, headers=HEADERS) as login_tab:
            assert trip_tab.get(LIST).json() == []
            login_tab.cookies.update(trip_tab.cookies)
            with ThreadPoolExecutor(max_workers=2) as pool:
                created = pool.submit(trip_tab.post, BASE, json={})
                assert inserted.wait(10)
                logged_in = pool.submit(login_tab.post, AUTH + "/login", json=CREDENTIALS)
                assert logged_in.result(timeout=15).status_code == 200
                result = created.result(timeout=15)
                assert result.status_code == 201
            assert [trip["trip_id"] for trip in login_tab.get(LIST).json()] == [result.json()["trip_id"]]
            assert trip_tab.get(LIST).json() == []
    finally:
        event.remove(engine, "after_cursor_execute", hold_insert)
        event.remove(engine, "before_cursor_execute", observe_claim)


def test_two_database_connections_share_last_daily_turn(concurrent_app, monkeypatch):
    app, sessions = concurrent_app
    monkeypatch.setenv("BL_GUEST_DAILY_TURNS", "1")
    model = ScriptedModelClient([{"intents": [{"kind": "smalltalk"}]}])
    app.dependency_overrides[get_model_client] = lambda: model
    ready = Barrier(2, timeout=10)

    def send(key, cookies):
        with TestClient(app, headers=HEADERS, cookies=cookies) as browser:
            ready.wait()
            return browser.post(MESSAGES, json={"event_id": key, "text": "你好"}).status_code

    with TestClient(app, headers=HEADERS) as browser, ThreadPoolExecutor(max_workers=2) as pool:
        assert browser.get(LIST).status_code == 200
        futures = [pool.submit(send, key, dict(browser.cookies)) for key in ("first", "second")]
        assert sorted(future.result(timeout=15) for future in futures) == [200, 429]
    with sessions() as session:
        assert list(session.scalars(select(AssistantUsage.turns))) == [1]
    assert len(model.calls) == 1


def test_failed_business_write_still_counts_called_model(concurrent_app, monkeypatch):
    app, sessions = concurrent_app
    monkeypatch.setenv("BL_GUEST_DAILY_TURNS", "1")
    model = ScriptedModelClient([{"intents": [{"kind": "smalltalk"}]}])
    app.dependency_overrides[get_model_client] = lambda: model

    def interrupted(*args, **kwargs):
        raise RuntimeError("business write interrupted")

    monkeypatch.setattr("bianliang.workflow.service.prepare_application", interrupted)
    with TestClient(app, headers=HEADERS) as browser:
        assert browser.get(LIST).json() == []
        turn = {"event_id": "interrupted", "text": "你好"}
        with pytest.raises(RuntimeError, match="business write interrupted"):
            browser.post(MESSAGES, json=turn)
        assert browser.post(MESSAGES, json=turn).status_code == 429
    with sessions() as session:
        assert list(session.scalars(select(AssistantUsage.turns))) == [1]
    assert len(model.calls) == 1
