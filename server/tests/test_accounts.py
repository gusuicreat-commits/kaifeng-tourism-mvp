from datetime import UTC, date, datetime, timedelta
import json
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.orm import Session

from bianliang.accounts.api import get_limiter
from bianliang.accounts.models import Account, AccountSession, AssistantUsage, EmailToken, GuestIdentity
from bianliang.accounts.quota import beijing_today
from bianliang.accounts.security import RateLimiter, digest
from bianliang.assistant.client import ScriptedModelClient
from bianliang.main import app
from bianliang.workflow.api import get_model_client
from bianliang.workflow.models import Conversation
from bianliang.workspace.models import TravelerNote, Trip
from tests.conftest import run_command
from tests.jobs_helpers import create_job, key_changes
from tests.s3_helpers import DATES, patch
from tests.test_workspace import BASE, confirm, create_trip, put_item

AUTH = "/api/v2/auth"
LIST = "/api/v2/me/trips"
MESSAGES = "/api/v2/assistant/messages"
ORIGIN = "http://testserver"
HEADERS = {"X-BL-CSRF": "1", "Origin": ORIGIN}
CREDENTIALS = {"email": "visitor@example.org", "password": "temporary-password"}
CONSENT = {"agreed": True, "agreement_version": "2026-11-27"}


@pytest.fixture
def db_session(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        engine = create_engine(url)
        try:
            with Session(engine, expire_on_commit=False) as session:
                yield session
        finally:
            engine.dispose()


@pytest.fixture
def browser(client, monkeypatch, tmp_path):
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "0")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", ORIGIN)
    monkeypatch.setenv("BL_MAIL_OUTBOX", str(tmp_path / "outbox"))
    limits = RateLimiter()
    app.dependency_overrides[get_limiter] = lambda: limits
    client.headers.update(HEADERS)
    return client


def mail_token(tmp_path, purpose):
    files = list((tmp_path / "outbox").glob("*.json"))
    message = json.loads(max(files, key=lambda path: path.stat().st_mtime_ns).read_text())
    assert message["to"] == CREDENTIALS["email"]
    link = urlsplit(message["link"])
    assert message["subject"] and message["link"] in message["body"]
    assert link.path == "/auth/" + purpose and not link.query
    assert message["link"].startswith(ORIGIN + "/auth/")
    return parse_qs(link.fragment)["token"][0]


def verified(browser, tmp_path):
    assert browser.post(AUTH + "/register", json=CREDENTIALS | CONSENT).status_code == 202
    token = mail_token(tmp_path, "verify-email")
    assert browser.post(AUTH + "/verify-email", json={"token": token}).status_code == 204


def login(browser, **overrides):
    response = browser.post(AUTH + "/login", json=CREDENTIALS | overrides)
    assert response.status_code == 200
    return response.json()


def test_account_deletion_requires_recent_session_bound_preview(browser, db_session, tmp_path):
    from tests.assistant_helpers import send

    verified(browser, tmp_path)
    original = login(browser)
    trip = create_trip(browser)['trip_id']
    send(browser, trip=trip, text='同行想拍照', result={'traveler_notes': [{'text': '想拍照', 'quote': '想拍照'}]})
    detached, _ = send(browser, result={'intents': [{'kind': 'smalltalk'}]})
    assert detached['trip_id'] is None
    browser.post(AUTH + '/forgot-password', json={'email': original['email']})
    assert db_session.scalar(select(func.count()).select_from(EmailToken)) == 1
    other_mail = tmp_path / 'outbox' / 'other.json'
    other_mail.write_text('{"to":"other@example.org"}')
    path = AUTH + '/me/deletion-preview'
    password = {'current_password': CREDENTIALS['password']}
    assert browser.post(path, json={'current_password': 'incorrect'}).status_code == 401
    def delete(client, token):
        return client.request('DELETE', AUTH + '/me', json={'confirmation_token': token})
    assert delete(browser, 'unissued').status_code == 403
    with TestClient(app, headers=HEADERS) as phone:
        login(phone)
        first = browser.post(path, json=password).json()
        assert first['trip_count'] == 1
        assert first['traveler_note_count'] == 1
        assert delete(phone, first['confirmation_token']).status_code == 403
        db_session.execute(update(AccountSession).where(AccountSession.token_hash == digest(browser.cookies['bl_session'])).values(
            deletion_expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db_session.commit()
        assert delete(browser, first['confirmation_token']).status_code == 403
        first = browser.post(path, json=password).json()
        second_trip = create_trip(phone)['trip_id']
        assert delete(browser, first['confirmation_token']).status_code == 409
        second = browser.post(path, json=password).json()
        assert second['trip_count'] == 2
        assert delete(browser, second['confirmation_token']).status_code == 204
        assert browser.get(AUTH + '/me').json() is phone.get(AUTH + '/me').json() is None
        assert phone.get(f'{BASE}/{second_trip}').status_code == 404
    assert list(other_mail.parent.glob('*.json')) == [other_mail]
    for table in (Account, AccountSession, EmailToken, TravelerNote, Trip, Conversation, AssistantUsage):
        assert db_session.scalar(select(func.count()).select_from(table)) == 0
    verified(browser, tmp_path)
    assert login(browser)['account_id'] != original['account_id'] and browser.get(LIST).json() == []


def test_guest_activity_renews_configured_retention(browser, db_session, monkeypatch):
    monkeypatch.setenv('BL_GUEST_RETENTION_DAYS', '7')
    browser.get(LIST)
    token = browser.cookies['bl_guest']
    guest = db_session.get(GuestIdentity, digest(token))
    old = datetime.now(UTC) - timedelta(days=6)
    guest.last_used_at = old
    guest.expires_at = old + timedelta(days=7)
    db_session.commit()
    response = browser.get(LIST)
    assert response.status_code == 200 and browser.cookies['bl_guest'] == token
    db_session.refresh(guest)
    assert guest.last_used_at > old and guest.expires_at - guest.last_used_at == timedelta(days=7)
    assert 'Max-Age=604800' in response.headers['set-cookie']


def test_email_lifecycle_and_local_logout(browser, tmp_path, db_session, monkeypatch):
    monkeypatch.setenv("BL_SESSION_DAYS", "2")
    assert browser.get(AUTH + "/me").json() is None
    assert not list(browser.cookies)
    for invalid in ({}, {"agreed": False, "agreement_version": "v1"}, {"agreed": True, "agreement_version": " "}):
        response = browser.post(AUTH + "/register", json=CREDENTIALS | invalid)
        assert response.status_code == 422 and CREDENTIALS["password"] not in response.text
    details = CREDENTIALS | CONSENT | {"email": "  VisITOR@Example.org "}
    created = browser.post(AUTH + "/register", json=details)
    duplicate = browser.post(AUTH + "/register", json=details | {"password": "another-password"})
    assert (created.status_code, created.content) == (duplicate.status_code, duplicate.content) == (202, b'{"status":"accepted"}')
    first = mail_token(tmp_path, "verify-email")
    account = db_session.scalar(select(Account))
    assert account.email == CREDENTIALS["email"] and account.agreement_version == CONSENT["agreement_version"]
    assert account.consented_at and account.password_hash.startswith("$argon2id$")
    assert db_session.scalar(select(EmailToken.token_hash)) == digest(first)
    attempts = [CREDENTIALS, CREDENTIALS | {"password": "wrong-password"}, CREDENTIALS | {"email": "absent@example.org"}]
    for values in attempts:
        denied = browser.post(AUTH + "/login", json=values)
        assert denied.status_code == 401 and denied.json() == {"detail": "invalid_credentials"}
    for email in ["absent@example.org", account.email]:
        sent = browser.post(AUTH + "/resend-verification", json={"email": email})
        assert (sent.status_code, sent.content) == (created.status_code, created.content)
    assert browser.post(AUTH + "/verify-email", json={"token": first}).status_code == 400
    token = mail_token(tmp_path, "verify-email")
    assert browser.post(AUTH + "/verify-email", json={"token": token}).status_code == 204
    assert browser.post(AUTH + "/verify-email", json={"token": token}).status_code == 400
    result = login(browser)
    assert result == browser.get(AUTH + "/me").json() == {"account_id": str(account.account_id), "email": account.email}
    stored = db_session.scalar(select(AccountSession))
    assert stored.token_hash == digest(browser.cookies["bl_session"]) and stored.device
    assert timedelta(hours=47) < stored.expires_at - stored.created_at < timedelta(hours=49)
    old_token = browser.cookies["bl_session"]
    with TestClient(app, headers=HEADERS) as phone:
        assert login(phone) == result and phone.cookies["bl_session"] != old_token
        assert browser.post(AUTH + "/logout").status_code == 204 and "bl_session" not in browser.cookies
        assert phone.get(AUTH + "/me").json() == result
        browser.cookies.set("bl_session", old_token)
        assert browser.get(AUTH + "/me").json() is None
        db_session.execute(update(AccountSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        assert phone.get(AUTH + "/me").json() is None


def test_password_change_and_reset(browser, tmp_path, db_session):
    verified(browser, tmp_path)
    result = login(browser)
    with TestClient(app, headers=HEADERS) as phone:
        login(phone)
        change = {"current_password": "wrong-password", "new_password": "changed-password"}
        assert browser.post(AUTH + "/change-password", json=change).status_code == 401
        assert phone.get(AUTH + "/me").json() == result
        change["current_password"] = CREDENTIALS["password"]
        assert browser.post(AUTH + "/change-password", json=change).status_code == 204
        assert browser.get(AUTH + "/me").json() == result and phone.get(AUTH + "/me").json() is None
        assert login(phone, password=change["new_password"]) == result
        sent = browser.post(AUTH + "/forgot-password", json={"email": "not-here@example.org"})
        valid = browser.post(AUTH + "/forgot-password", json={"email": result["email"]})
        assert (sent.status_code, sent.content) == (valid.status_code, valid.content)
        token = mail_token(tmp_path, "reset-password")
        assert browser.post(AUTH + "/verify-email", json={"token": token}).status_code == 400
        reset = {"token": token, "new_password": "reset-password"}
        db_session.execute(update(EmailToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        assert browser.post(AUTH + "/reset-password", json=reset).status_code == 400
        assert browser.post(AUTH + "/forgot-password", json={"email": result["email"]}).status_code == 202
        reset["token"] = mail_token(tmp_path, "reset-password")
        assert browser.post(AUTH + "/reset-password", json=reset).status_code == 204
        assert browser.post(AUTH + "/reset-password", json=reset).status_code == 400
        for device in (browser, phone):
            assert device.get(AUTH + "/me").json() is None
        assert browser.post(AUTH + "/login", json=CREDENTIALS | {"password": change["new_password"]}).status_code == 401
        assert login(browser, password=reset["new_password"]) == result


def test_csrf_and_production_identity(browser, monkeypatch, db_session, smtp_environment):
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "1")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://testserver")
    with TestClient(app, base_url="https://testserver") as secure:
        origin = {"Origin": "https://testserver"}
        for headers in [origin, {"X-BL-CSRF": "1", "Origin": "null"}, {"X-BL-CSRF": "1", "Origin": "https://other.example"}]:
            for path, body in [(BASE, {}), (AUTH + "/register", CREDENTIALS | CONSENT)]:
                denied = secure.post(path, json=body, headers=headers | {"X-BL-Owner": "legacy"})
                assert denied.status_code == 403 and denied.json() == {"detail": "csrf_failed"}
        assert db_session.scalar(select(func.count()).select_from(GuestIdentity)) == 0
        allowed = origin | {"X-BL-CSRF": "1", "X-BL-Owner": "legacy"}
        created = secure.post(BASE, headers=allowed, json={})
        assert created.status_code == 201
        cookie = created.headers["set-cookie"]
        assert all(item in cookie for item in ("__Host-bl_guest=", "HttpOnly", "Secure", "SameSite=lax", "Path=/"))
        trip = db_session.get(Trip, UUID(created.json()["trip_id"]))
        assert trip.owner_ref.startswith("guest:") and trip.owner_ref != secure.cookies["__Host-bl_guest"]
        assert db_session.scalar(select(GuestIdentity.token_hash)) == digest(secure.cookies["__Host-bl_guest"])
        with TestClient(app, base_url="https://testserver") as other:
            assert other.get(BASE + "/" + str(trip.trip_id), headers={"X-BL-Owner": trip.owner_ref}).status_code == 404


def test_email_and_ip_rate_windows(browser, monkeypatch):
    now = 100
    monkeypatch.setattr("bianliang.accounts.security.monotonic", lambda: now)
    path = AUTH + "/forgot-password"
    for index in range(8):
        assert browser.post(path, json={"email": "Same@example.org"}).status_code == 202
    assert browser.post(path, json={"email": "  SAME@example.org"}).status_code == 429
    for index in range(31):
        assert browser.post(path, json={"email": f"different{index}@example.org"}).status_code == 202
    limited = browser.post(path, json={"email": "another@example.org"}, headers={"X-Forwarded-For": "192.0.2.1"})
    assert limited.status_code == 429 and limited.json()["detail"] == "auth_rate_limited"
    assert int(limited.headers["Retry-After"]) == 900
    now += 901
    assert browser.post(path, json={"email": "same@example.org"}).status_code == 202


@pytest.mark.parametrize("route,body", [("register", CREDENTIALS | CONSENT), ("resend-verification", {"email": CREDENTIALS["email"]}),
                                         ("login", CREDENTIALS), ("forgot-password", {"email": CREDENTIALS["email"]})])
def test_email_limits_cover_auth_routes(browser, route, body):
    for attempt in range(9):
        response = browser.post(AUTH + "/" + route, json=body)
        assert (response.status_code == 429) == (attempt == 8)


def test_guest_transfer_includes_jobs_and_history(browser, db_session, imported_data, tmp_path):
    private_trip = create_trip(browser)
    trial_token = browser.cookies["bl_guest"]
    trip = put_item(browser, private_trip, "place:p1")
    snapshot = confirm(browser, trip)["snapshot"]
    patch(browser, trip, key_changes())
    job = create_job(browser, trip)
    model = ScriptedModelClient([{"traveler_notes": [{"text": "同行想拍照", "quote": "想拍照"}]}])
    app.dependency_overrides[get_model_client] = lambda: model
    turn = {"trip_id": trip["trip_id"], "event_id": "one-turn", "text": "同行想拍照"}
    response = browser.post(MESSAGES, json=turn)
    assert response.status_code == 200
    paths = [BASE + "/" + trip["trip_id"], f"{BASE}/{trip['trip_id']}/interests/snapshots/{snapshot['snapshot_id']}",
             "/api/v2/planning-jobs/" + job["job_id"], "/api/v2/assistant/conversations/" + response.json()["conversation_id"],
             f"{BASE}/{trip['trip_id']}/traveler-notes"]
    before = [browser.get(path).json() for path in paths]
    listing = browser.get(LIST).json()
    assert len(listing) == 1 and listing[0]["start_date"] == DATES["start_date"]
    assert listing[0]["title"] == "开封行程 · " + snapshot["entries"][0]["title"]
    assert browser.get(LIST + "/current").json() == listing[0]
    verified(browser, tmp_path)
    first = login(browser)
    assert "bl_guest" not in browser.cookies
    for path, previous in zip(paths, before, strict=True):
        restored = browser.get(path)
        assert restored.status_code == 200 and restored.json() == previous
    assert browser.get(LIST).json() == listing
    assert browser.post(MESSAGES, json=turn).json() == response.json() and len(model.calls) == 1
    assert login(browser) == first and len(browser.get(LIST).json()) == 1
    with TestClient(app, headers=HEADERS) as other:
        other.cookies.set("bl_guest", trial_token, domain="testserver.local", path="/")
        for path in paths:
            assert other.get(path).status_code == 404
        second_email = "other@example.org"
        assert other.post(AUTH + "/register", json=CREDENTIALS | CONSENT | {"email": second_email}).status_code == 202
        email = next(json.loads(path.read_text()) for path in (tmp_path / "outbox").glob("*.json") if second_email in path.read_text())
        token = parse_qs(urlsplit(email["link"]).fragment)["token"][0]
        assert other.post(AUTH + "/verify-email", json={"token": token}).status_code == 204
        assert login(other, email=second_email) != first
        assert other.get(LIST).json() == []
        denied = other.get(paths[0])
        assert denied.status_code == 404 and denied.json() == {"detail": "trip_not_found"}
    with TestClient(app, headers=HEADERS) as phone:
        assert login(phone) == first
        assert phone.get(paths[-1]).json() == before[-1]
    expected = "acct:" + first["account_id"]
    assert db_session.scalar(select(Trip.owner_ref)) == db_session.scalar(select(Conversation.owner_ref)) == expected


def test_transfer_rolls_back_before_guest_cookie_is_consumed(browser, db_session, tmp_path):
    trip = create_trip(browser)
    verified(browser, tmp_path)
    token = browser.cookies["bl_guest"]
    connection = db_session.get_bind()

    def fail_claim(conn, cursor, statement, params, context, many):
        if statement.startswith("UPDATE conversations"):
            raise RuntimeError("interrupted transfer")

    event.listen(connection, "before_cursor_execute", fail_claim)
    try:
        with pytest.raises(RuntimeError, match="interrupted transfer"):
            login(browser)
    finally:
        event.remove(connection, "before_cursor_execute", fail_claim)
    assert browser.cookies["bl_guest"] == token and "bl_session" not in browser.cookies
    assert db_session.get(GuestIdentity, digest(token)) and browser.get(LIST).json()[0]["trip_id"] == trip["trip_id"]
    login(browser)
    assert browser.get(LIST).json()[0]["trip_id"] == trip["trip_id"]


def test_daily_message_limits_and_idempotency(browser, monkeypatch, tmp_path, db_session):
    monkeypatch.setenv("BL_GUEST_DAILY_TURNS", "1")
    monkeypatch.setenv("BL_ACCOUNT_DAILY_TURNS", "2")
    day = date(2026, 11, 27)
    monkeypatch.setattr("bianliang.accounts.quota.beijing_today", lambda: day)
    model = ScriptedModelClient([{"intents": [{"kind": "smalltalk"}]}] * 5)
    app.dependency_overrides[get_model_client] = lambda: model

    def message(key):
        return browser.post(MESSAGES, json={"event_id": key, "text": "你好"})

    assert message("first").status_code == 200 and message("first").status_code == 200
    guest_id = db_session.get(GuestIdentity, digest(browser.cookies["bl_guest"])).guest_id
    denied = message("guest-limit")
    assert denied.status_code == 429 and denied.json()["detail"] == "assistant_daily_limit" and len(model.calls) == 1
    assert "明天" in denied.json()["message"] and denied.json()["limit"] == 1
    day += timedelta(days=1)
    assert message("tomorrow").status_code == 200
    verified(browser, tmp_path)
    account = login(browser)
    assert message("tomorrow").status_code == 200
    for key in ["second", "third"]:
        assert message(key).status_code == 200
    assert message("account-limit").status_code == 429 and len(model.calls) == 4
    owners = (f"guest:{guest_id}", "acct:" + account["account_id"])
    assert list(db_session.scalars(select(AssistantUsage.turns).where(AssistantUsage.owner_ref.in_(owners)))) == [2]


def test_team_accounts_skip_daily_limit_and_send_no_mail(browser, monkeypatch, db_session, capsys, tmp_path):
    from sqlalchemy.orm import sessionmaker
    from bianliang.accounts import team

    monkeypatch.setenv("BL_REGISTRATION", "closed")
    monkeypatch.setenv("BL_ACCOUNT_DAILY_TURNS", "1")
    model = ScriptedModelClient([{"intents": [{"kind": "smalltalk"}]}] * 3)
    app.dependency_overrides[get_model_client] = lambda: model
    factory = sessionmaker(db_session.get_bind(), expire_on_commit=False)

    def run(*argv):
        team.main(list(argv), factory)
        return [line.split("\t") for line in capsys.readouterr().out.splitlines()]

    [[email, password]] = run("add", " Team1@Bianliang.TEST ")
    assert email == "team1@bianliang.test" and len(password) == 10
    account = login(browser, email=email, password=password)
    for key in ["one", "two", "three"]:
        assert browser.post(MESSAGES, json={"event_id": key, "text": "你好"}).status_code == 200
    assert db_session.scalar(select(func.count()).select_from(AssistantUsage).where(
        AssistantUsage.owner_ref == "acct:" + account["account_id"])) == 0
    assert run("list") == [[email]]
    browser.post(AUTH + "/forgot-password", json={"email": email})
    assert not list((tmp_path / "outbox").glob("*.json"))
    [[_, renewed]] = run("reset", email)
    assert browser.get(AUTH + "/me").json() is None
    assert browser.post(AUTH + "/login", json={"email": email, "password": password}).status_code == 401
    login(browser, email=email, password=renewed)

    browser.post(AUTH + "/logout")
    monkeypatch.setenv("BL_REGISTRATION", "open")
    verified(browser, tmp_path)
    regular = db_session.scalar(select(Account.password_hash).where(Account.email == CREDENTIALS["email"]))
    for argv in [("add", "team2@bianliang.test", CREDENTIALS["email"]), ("reset", email, CREDENTIALS["email"]),
                 ("add", "team3@example.org")]:
        with pytest.raises(SystemExit):
            run(*argv)
        assert capsys.readouterr().out == ""
    db_session.expire_all()
    assert db_session.scalar(select(Account.password_hash).where(Account.email == CREDENTIALS["email"])) == regular
    assert run("list") == [[email]]
    login(browser, email=email, password=renewed)


def test_current_trip_excludes_finished_and_preserves_history(browser, db_session):
    assert browser.get(LIST + "/current").json() is None
    first, second = [create_trip(browser)["trip_id"] for _ in range(2)]
    db_session.execute(update(Trip).where(Trip.trip_id == UUID(second)).values(lifecycle="confirmed", updated_at=func.clock_timestamp()))
    assert browser.get(LIST + "/current").json()["trip_id"] == second
    path = f"{BASE}/{second}/lifecycle"
    for action, state in [("start", "in_progress"), ("finish", "finished"), ("finish", "finished")]:
        result = browser.post(path, json={"action": action, "idempotency_key": action})
        assert result.status_code == 200 and result.json() == {"lifecycle": state}
    assert browser.get(LIST + "/current").json()["trip_id"] == first
    assert {row["trip_id"]: row["lifecycle"] for row in browser.get(LIST).json()} == {first: "draft", second: "finished"}


def test_quota_day_changes_at_beijing_midnight():
    midnight = datetime(2026, 11, 27, 16, tzinfo=UTC)
    assert beijing_today(midnight - timedelta(microseconds=1)) == date(2026, 11, 27)
    assert beijing_today(midnight) == date(2026, 11, 28)


def test_mixed_test_header_mode_keeps_legacy_and_cookie_paths_apart(client, monkeypatch, smtp_environment):
    """浏览器端到端测试用的 mixed：带 X-BL-Owner 走旧测试身份，不带的走真实游客 Cookie；正式环境两者都不认头。"""
    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "mixed")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://testserver")
    with TestClient(app) as legacy_client:
        legacy = legacy_client.post(BASE, json={}, headers={"X-BL-Owner": "dev-mixed"})
        assert legacy.status_code == 201 and "set-cookie" not in legacy.headers
        assert legacy_client.get(f"{BASE}/{legacy.json()['trip_id']}", headers={"X-BL-Owner": "dev-mixed"}).status_code == 200
    with TestClient(app) as guest_client:
        guest = guest_client.post(BASE, json={}, headers={"X-BL-CSRF": "1", "Origin": "http://testserver"})
        assert guest.status_code == 201 and "bl_guest" in guest_client.cookies
        trip_id = guest.json()["trip_id"]
        assert guest_client.get(f"{BASE}/{trip_id}").status_code == 200
        assert guest_client.post(BASE, json={}).json() == {"detail": "csrf_failed"}
    with TestClient(app) as outsider:
        assert outsider.get(f"{BASE}/{trip_id}", headers={"X-BL-Owner": "dev-mixed"}).status_code == 404
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://testserver")
    with TestClient(app, base_url="https://testserver") as secure:
        created = secure.post(BASE, json={}, headers={"X-BL-Owner": "dev-mixed", "X-BL-CSRF": "1", "Origin": "https://testserver"})
        assert created.status_code == 201 and "__Host-bl_guest" in secure.cookies


def test_development_origin_treats_localhost_and_loopback_alike(monkeypatch):
    from bianliang.accounts.config import AccountSettings
    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://127.0.0.1:5178")
    config = AccountSettings()
    assert config.origin_allowed("http://localhost:5178") and config.origin_allowed("http://127.0.0.1:5178")
    assert not config.origin_allowed("http://localhost:5179") and not config.origin_allowed("http://evil.example:5178")
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://bianliang.example")
    config = AccountSettings()
    assert config.origin_allowed("https://bianliang.example") and not config.origin_allowed("https://localhost")


def test_registration_can_be_closed_while_login_keeps_working(browser, db_session, tmp_path, monkeypatch):
    verified(browser, tmp_path)
    assert browser.get(AUTH + "/options").json() == {"registration_open": True}
    monkeypatch.setenv("BL_REGISTRATION", "closed")
    assert browser.get(AUTH + "/options").json() == {"registration_open": False}
    response = browser.post(AUTH + "/register", json=CREDENTIALS | CONSENT | {"email": "someone-else@example.com"})
    assert response.status_code == 403 and response.json()["detail"] == "registration_closed"
    assert db_session.scalar(select(func.count()).select_from(Account)) == 1
    assert login(browser)["email"] == CREDENTIALS["email"]


def test_extra_lan_origin_is_accepted_only_over_http(monkeypatch):
    from bianliang.accounts.config import AccountSettings

    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://172.20.10.10:5178")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "http://My-Mac.local:5178, ")
    settings = AccountSettings()
    assert settings.origin_allowed("http://172.20.10.10:5178") and settings.origin_allowed("http://my-mac.local:5178")
    assert not settings.origin_allowed("http://other.local:5178")
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://bianliang.example")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "https://my-mac.local:5178")
    assert not AccountSettings().origin_allowed("https://my-mac.local:5178")


def test_lan_mode_accepts_private_addresses_on_the_same_port_after_network_changes(monkeypatch):
    from bianliang.accounts.config import AccountSettings

    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://172.20.10.10:5178")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "lan")
    settings = AccountSettings()
    for origin in ("http://10.16.75.74:5178", "http://192.168.1.8:5178", "http://MacBook.local:5178"):
        assert settings.origin_allowed(origin), origin
    for origin in ("http://10.16.75.74:5179", "https://10.16.75.74:5178", "http://8.8.8.8:5178", "http://evil.example:5178"):
        assert not settings.origin_allowed(origin), origin


def test_tunnel_mode_accepts_only_https_quick_tunnel_hosts_outside_production(monkeypatch):
    from bianliang.accounts.config import AccountSettings

    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://10.16.75.74:5178")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "lan,tunnel")
    settings = AccountSettings()
    assert settings.origin_allowed("https://quiet-river-1234.trycloudflare.com")
    for origin in ("http://quiet-river-1234.trycloudflare.com", "https://quiet-river-1234.trycloudflare.com:8443",
                   "https://trycloudflare.com.evil.example", "https://evil-trycloudflare.com"):
        assert not settings.origin_allowed(origin), origin
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "lan")
    assert not AccountSettings().origin_allowed("https://quiet-river-1234.trycloudflare.com")
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://bianliang.example")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "tunnel")
    assert not AccountSettings().origin_allowed("https://quiet-river-1234.trycloudflare.com")


def test_https_origin_is_secure_without_production_mail(monkeypatch):
    """没配发信邮箱、按 development 跑在公网 HTTPS 地址上时，游客 Cookie 也只走加密连接。"""
    from bianliang.accounts.config import AccountSettings

    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://43.0.113.70")
    monkeypatch.setenv("BL_EXTRA_ORIGINS", "lan,tunnel")
    settings = AccountSettings()
    assert settings.secure and settings.cookie_name("guest") == "__Host-bl_guest"
    assert settings.origin_allowed("https://43.0.113.70")
    assert not settings.origin_allowed("https://quiet-river-1234.trycloudflare.com")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://172.20.10.10:5178")
    assert not AccountSettings().secure and AccountSettings().cookie_name("guest") == "bl_guest"


def test_https_origin_sets_secure_host_cookie_in_development(browser, monkeypatch):
    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://testserver")
    with TestClient(app, base_url="https://testserver") as client:
        created = client.post(BASE, json={}, headers={"X-BL-CSRF": "1", "Origin": "https://testserver"})
        assert created.status_code == 201
        cookie = created.headers["set-cookie"]
        assert cookie.startswith("__Host-bl_guest=") and "Secure" in cookie and "HttpOnly" in cookie

