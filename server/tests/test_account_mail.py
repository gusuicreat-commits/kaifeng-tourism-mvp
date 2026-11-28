from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from html import unescape
import re
import runpy
import smtplib
import ssl
import sys
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import Session

from bianliang.accounts.api import get_limiter
from bianliang.accounts.config import AccountSettings, MailConfigurationError, SMTPSettings
from bianliang.accounts.mail import AccountMail, DevelopmentMailbox, MailDeliveryError, SMTPMailer, create_mailer
from bianliang.accounts.models import Account, EmailToken
from bianliang.accounts.security import RateLimiter, digest
from bianliang.db import get_session
from bianliang.main import create_app
from tests.conftest import run_command


RECIPIENT = "traveler@example.test"
LINK = "https://travel.example.test/auth/verify-email#token=sample_token"
AUTH = "/api/v2/auth"
REGISTRATION = {"password": "temporary-password", "agreed": True, "agreement_version": "2026-11-27"}


@pytest.fixture
def smtp(smtp_environment, monkeypatch):
    connection = Mock(spec=["login", "starttls", "send_message", "close"])
    secure = Mock(return_value=connection)
    upgrade = Mock(return_value=connection)
    delay = Mock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    monkeypatch.setattr(smtplib, "SMTP", upgrade)
    monkeypatch.setattr("bianliang.accounts.mail.sleep", delay)
    return connection, secure, upgrade, delay


@pytest.mark.parametrize(("security", "purpose", "subject", "button", "term", "notice"), [
    ("ssl", "verify", "请验证你的邮箱", "验证邮箱", "24 小时", "如果不是你本人注册，请忽略这封邮件"),
    ("starttls", "reset", "重设密码", "设置新密码", "30 分钟", "如果不是你本人操作，请忽略，你的密码不会改变"),
])
def test_smtp_transport_and_multipart(smtp, monkeypatch, security, purpose, subject, button, term, notice):
    connection, secure, upgrade, delay = smtp
    if security == "starttls":
        monkeypatch.setenv("BL_SMTP_SECURITY", security)
        monkeypatch.setenv("BL_SMTP_PORT", "587")
        monkeypatch.setenv("BL_SMTP_TIMEOUT", "2.5")
    settings = SMTPSettings.from_env()
    link = LINK.replace("verify-email", "reset-password") if purpose == "reset" else LINK
    SMTPMailer(settings).send(AccountMail(RECIPIENT, purpose, link))

    if security == "ssl":
        assert secure.call_args.args == ("smtp.example.test", 465)
        assert secure.call_args.kwargs["timeout"] == 10
        context = secure.call_args.kwargs["context"]
        upgrade.assert_not_called()
        connection.starttls.assert_not_called()
        steps = ["login", "send_message", "close"]
    else:
        upgrade.assert_called_once_with("smtp.example.test", 587, timeout=2.5)
        context = connection.starttls.call_args.kwargs["context"]
        secure.assert_not_called()
        steps = ["starttls", "login", "send_message", "close"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert [call[0] for call in connection.mock_calls] == steps
    connection.login.assert_called_once_with("sender@example.test", "test-only-smtp-credential")
    delay.assert_not_called()

    raw = connection.send_message.call_args.args[0].as_bytes(policy=policy.SMTP)
    assert b"From: =?utf-8?" in raw
    message = BytesParser(policy=policy.default).parsebytes(raw)
    assert str(message["From"]) == "汴梁游记 <sender@example.test>"
    assert str(message["To"]) == RECIPIENT
    assert str(message["Subject"]) == f"【汴梁游记】{subject}"
    assert message["Date"].datetime.tzinfo is not None
    assert str(message["Message-ID"]).endswith("@example.test>")
    assert [part.get_content_type() for part in message.iter_parts()] == ["text/plain", "text/html"]
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    assert (term in plain and term in html and notice in plain and notice in html
            and link in plain.splitlines() and button in plain and f">{button}</a>" in html)
    assert [unescape(href) for href in re.findall(r'href="([^"]+)"', html)] == [link]
    assert link in unescape(html) and "<img" not in html and "<style" not in html


@pytest.mark.parametrize(("error", "reason", "attempts"), [
    (ConnectionRefusedError(RECIPIENT), "connection", 3),
    (smtplib.SMTPDataError(451, b"temporary"), "rejected", 3),
    (smtplib.SMTPRecipientsRefused({RECIPIENT: (450, b"temporary")}), "rejected", 3),
    (smtplib.SMTPDataError(554, b"permanent"), "rejected", 1),
    (smtplib.SMTPAuthenticationError(454, b"auth failure"), "authentication", 1),
    (smtplib.SMTPAuthenticationError(535, b"bad credentials"), "authentication", 1),
    (ssl.SSLCertVerificationError("untrusted"), "certificate", 1),
])
def test_smtp_retry_policy(smtp, error, reason, attempts):
    connection, secure, _, delay = smtp
    if isinstance(error, smtplib.SMTPAuthenticationError):
        connection.login.side_effect = error
    elif isinstance(error, (ConnectionRefusedError, ssl.SSLError)):
        secure.side_effect = error
    else:
        connection.send_message.side_effect = error
    with pytest.raises(MailDeliveryError, match=reason):
        create_mailer(AccountSettings()).send(AccountMail(RECIPIENT, "verify", LINK))
    assert secure.call_count == attempts
    assert [call.args for call in delay.call_args_list] == ([(1,), (2,)] if attempts == 3 else [])


@pytest.mark.parametrize("recipient", [
    f"{RECIPIENT}\r\nBcc: attacker@example.test",
    f"{RECIPIENT}, attacker@example.test",
    f"Someone <{RECIPIENT}>",
    "invalid@",
])
def test_recipient_must_be_one_bare_mailbox(smtp, recipient):
    _, secure, _, _ = smtp
    with pytest.raises(MailDeliveryError, match="recipient"):
        create_mailer(AccountSettings()).send(AccountMail(recipient, "verify", LINK))
    secure.assert_not_called()


@pytest.mark.parametrize("backend", [None, "outbox"])
def test_production_requires_smtp_on_startup(monkeypatch, backend):
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.delenv("BL_PUBLIC_BASE_URL", raising=False)
    if backend is None:
        monkeypatch.delenv("BL_MAIL_BACKEND")
    with pytest.raises(MailConfigurationError, match="BL_MAIL_BACKEND"):
        with TestClient(create_app()):
            pytest.fail("startup accepted outbox in production")


@pytest.mark.parametrize(("name", "value"), [
    ("BL_SMTP_HOST", ""), ("BL_SMTP_USERNAME", ""), ("BL_SMTP_PASSWORD", ""), ("BL_MAIL_FROM", ""),
    ("BL_SMTP_PORT", "65536"), ("BL_SMTP_PORT", "smtp"), ("BL_SMTP_SECURITY", "plain"),
    ("BL_MAIL_FROM", "bad@"), ("BL_MAIL_FROM", "mail@example.test\nBcc: other@example.test"),
    ("BL_MAIL_FROM_NAME", "test\nCc:"), ("BL_SMTP_TIMEOUT", "nan"), ("BL_SMTP_TIMEOUT", "0"),
])
def test_invalid_smtp_config_fails_startup(smtp_environment, monkeypatch, name, value):
    monkeypatch.setenv("BL_AUTH_ENV", "production")
    monkeypatch.delenv("BL_PUBLIC_BASE_URL", raising=False)
    monkeypatch.setenv(name, value)
    with pytest.raises(MailConfigurationError, match=name) as failure:
        with TestClient(create_app()):
            pytest.fail("startup accepted invalid SMTP settings")
    assert "test-only-smtp-credential" not in str(failure.value)


def test_development_defaults_to_outbox(monkeypatch, tmp_path):
    monkeypatch.setenv("BL_AUTH_ENV", "development")
    monkeypatch.delenv("BL_MAIL_BACKEND")
    monkeypatch.delenv("BL_PUBLIC_BASE_URL", raising=False)
    monkeypatch.setenv("BL_MAIL_OUTBOX", str(tmp_path))
    mailbox = create_mailer(AccountSettings())
    assert isinstance(mailbox, DevelopmentMailbox)
    assert mailbox.directory == tmp_path
    with TestClient(create_app()):
        assert not list(tmp_path.iterdir())


@pytest.fixture(scope="module")
def mail_database(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        engine = create_engine(url)
        try:
            yield engine
        finally:
            engine.dispose()


@pytest.fixture
def mail_app(mail_database, monkeypatch, tmp_path):
    monkeypatch.setenv("BL_MAIL_OUTBOX", str(tmp_path))
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "https://travel.example.test")
    app = create_app()

    def open_session():
        with Session(mail_database) as session:
            yield session

    limiter = RateLimiter()
    app.dependency_overrides.update({get_session: open_session, get_limiter: lambda: limiter})
    return app


def test_http_mail_runs_after_commit_and_response(smtp, mail_app, mail_database, tmp_path, caplog):
    connection, secure, _, delay = smtp
    responses, delivered_links, observations = [], [], []

    async def observe(scope, receive, send):
        async def record(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                responses.append(scope["path"])
        await mail_app(scope, receive, record)

    def capture_delivery(message):
        plain = message.get_body(preferencelist=("plain",)).get_content()
        link = next(line for line in plain.splitlines() if line.startswith("https://"))
        delivered_links.append(link)
        with Session(mail_database) as verifier:
            token = verifier.get(EmailToken, digest(link.split("#token=")[1]))
            recipient = verifier.get(Account, token.account_id).email if token is not None else None
            observations.append((responses[-1] if responses else None, recipient, token.purpose if token else None))

    connection.send_message.side_effect = capture_delivery
    with TestClient(observe, headers={"X-BL-CSRF": "1"}) as client:
        def expect_accepted(route, data):
            response = client.post(f"{AUTH}/{route}", json=data)
            assert response.status_code == 202 and response.json() == {"status": "accepted"}

        expect_accepted("register", REGISTRATION | {"email": "  Traveler@Example.test  "})
        expect_accepted("register", REGISTRATION | {"email": RECIPIENT})
        expect_accepted("resend-verification", {"email": RECIPIENT})
        assert len(delivered_links) == 2 and delivered_links[0] != delivered_links[1]
        body = {"token": delivered_links[-1].split("#token=")[1]}
        assert client.post(f"{AUTH}/verify-email", json=body).status_code == 204
        expect_accepted("forgot-password", {"email": RECIPIENT})
        assert observations == [(f"{AUTH}/{route}", RECIPIENT, purpose) for route, purpose in (
            ("register", "verify"), ("resend-verification", "verify"), ("forgot-password", "reset"),
        )]
        assert all(str(call.args[0]["To"]) == RECIPIENT for call in connection.send_message.call_args_list)

        connection.login.side_effect = smtplib.SMTPAuthenticationError(
            535, f"{RECIPIENT} {delivered_links[-1]} test-only-smtp-credential".encode())
        expect_accepted("forgot-password", {"email": RECIPIENT})
        expect_accepted("forgot-password", {"email": "unknown@example.test"})
        injected = client.post(f"{AUTH}/register", json=REGISTRATION | {"email": f"{RECIPIENT}\nBcc: foo@example.test"})
        assert injected.status_code == 422 and injected.json() == {"detail": "invalid_account_request"}

    assert secure.call_count == 4 and not list(tmp_path.iterdir())
    delay.assert_not_called()
    records = [record for record in caplog.records if record.name == "bianliang.accounts.mail"]
    assert len(records) == 1 and records[0].exc_info is None
    assert "purpose=reset reason=authentication smtp_code=535" in records[0].message
    assert "发信账号或授权码不对" in records[0].message
    for value in (RECIPIENT, delivered_links[-1], body["token"], "https://", "test-only-smtp-credential"):
        assert value not in caplog.text


@pytest.mark.parametrize(("route", "purpose"), [
    ("register", "verify"), ("resend-verification", "verify"), ("forgot-password", "reset"),
])
def test_commit_failure_discards_mail(smtp, mail_app, mail_database, route, purpose):
    _, secure, _, _ = smtp
    email = f"rollback-{route}@example.test"
    if route != "register":
        with Session(mail_database) as session, session.begin():
            account = Account(email=email, password_hash="unused", agreement_version="test",
                              verified_at=datetime.now(UTC) if purpose == "reset" else None)
            session.add(account)
            session.flush()
            session.add(EmailToken(token_hash=digest(email), account_id=account.account_id,
                                   purpose=purpose, expires_at=datetime.now(UTC)))

    def fail_commit(session):
        raise RuntimeError("forced commit failure")

    def failing_session():
        with Session(mail_database) as session:
            event.listen(session, "before_commit", fail_commit)
            yield session

    mail_app.dependency_overrides[get_session] = failing_session
    data = {"email": email}
    if route == "register":
        data |= REGISTRATION
    with TestClient(mail_app, headers={"X-BL-CSRF": "1"}, raise_server_exceptions=False) as client:
        assert client.post(f"{AUTH}/{route}", json=data).status_code == 500
    secure.assert_not_called()
    with Session(mail_database) as verifier:
        account = verifier.scalar(select(Account).where(Account.email == email))
        if route == "register":
            assert account is None
        else:
            assert verifier.scalars(select(EmailToken.token_hash).where(
                EmailToken.account_id == account.account_id)).all() == [digest(email)]


def test_smtp_erase_recipient_has_no_side_effect(smtp):
    _, secure, upgrade, _ = smtp
    create_mailer(AccountSettings()).erase_recipient(RECIPIENT)
    secure.assert_not_called()
    upgrade.assert_not_called()


def test_outbox_does_not_recreate_mail_after_account_deletion(mail_app, mail_database, tmp_path):
    email = "deleted-before-outbox@example.test"

    async def delete_before_background(scope, receive, send):
        async def observe(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                with Session(mail_database) as session, session.begin():
                    account = session.scalar(select(Account).where(Account.email == email).with_for_update())
                    session.execute(delete(EmailToken).where(EmailToken.account_id == account.account_id))
                    session.delete(account)
                    DevelopmentMailbox(tmp_path).erase_recipient(email)
        await mail_app(scope, receive, observe)

    with TestClient(delete_before_background, headers={"X-BL-CSRF": "1"}) as client:
        response = client.post(f"{AUTH}/register", json=REGISTRATION | {"email": email})
    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize(("error", "expected"), [
    (None, "已发送"),
    (smtplib.SMTPAuthenticationError(535, b"test-only-smtp-credential"), "发信账号或授权码不对"),
    (ConnectionRefusedError(RECIPIENT), "无法连接"),
    (ssl.SSLCertVerificationError("untrusted"), "证书校验失败"),
    (smtplib.SMTPDataError(550, RECIPIENT.encode()), "拒绝发信"),
])
def test_mail_check_cli(smtp, monkeypatch, capsys, error, expected):
    connection, secure, _, _ = smtp
    if isinstance(error, smtplib.SMTPAuthenticationError):
        connection.login.side_effect = error
    elif isinstance(error, smtplib.SMTPResponseException):
        connection.send_message.side_effect = error
    else:
        secure.side_effect = error
    monkeypatch.setattr(sys, "argv", ["mail_check", "--to", RECIPIENT])
    with pytest.raises(SystemExit) as result:
        runpy.run_module("bianliang.accounts.mail_check", run_name="__main__")
    stdout, stderr = capsys.readouterr()
    assert result.value.code == (0 if error is None else 1)
    assert expected in stdout and not stderr
    assert "test-only-smtp-credential" not in stdout and RECIPIENT not in stdout
    if error is None:
        message = connection.send_message.call_args.args[0]
        assert str(message["To"]) == RECIPIENT and str(message["Subject"]) == "【汴梁游记】发信自检"
