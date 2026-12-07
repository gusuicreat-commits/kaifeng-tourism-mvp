from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
import secrets
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from bianliang.accounts.identity import claim_guest, cookie_hash, set_cookie
from bianliang.accounts.mail import AccountMail, LinkPurpose
from bianliang.accounts.models import Account, AccountSession, EmailToken
from bianliang.accounts.security import digest, matches_password, password_hash


@dataclass(frozen=True, repr=False)
class IssuedLink:
    account_id: UUID
    mail: AccountMail


def issue_link(session, account, purpose: LinkPurpose, config) -> IssuedLink:
    verify = purpose == "verify"
    token = secrets.token_urlsafe(32)
    session.execute(delete(EmailToken).where(EmailToken.account_id == account.account_id, EmailToken.purpose == purpose))
    session.add(EmailToken(token_hash=digest(token), account_id=account.account_id, purpose=purpose,
                           expires_at=datetime.now(UTC) + timedelta(minutes=1440 if verify else 30)))
    session.flush()
    page = "verify-email" if verify else "reset-password"
    return IssuedLink(account.account_id, AccountMail(account.email, purpose, f"{config.origin}/auth/{page}#token={token}"))


def register(session, body, config) -> IssuedLink | None:
    account = session.scalar(insert(Account).values(
        email=body.email, password_hash=password_hash(body.password.get_secret_value()), agreement_version=body.agreement_version,
    ).on_conflict_do_nothing(index_elements=[Account.email]).returning(Account))
    if account:
        return issue_link(session, account, "verify", config)
    return None


def request_link(session, email, purpose: LinkPurpose, config) -> IssuedLink | None:
    account = session.scalar(select(Account).where(Account.email == email).with_for_update())
    # 队友账号（bianliang.accounts.team）的邮箱只是登录名，归属没有核实，不发任何邮件。
    if account and not account.unlimited_turns and ((account.verified_at is None) == (purpose == "verify")):
        return issue_link(session, account, purpose, config)
    return None


def redeem(session, token, purpose, limiter):
    token_hash = digest(token.get_secret_value())
    valid = (EmailToken.token_hash == token_hash, EmailToken.purpose == purpose, EmailToken.expires_at > datetime.now(UTC))
    account = session.scalar(select(Account).join(EmailToken).where(*valid).with_for_update(of=Account))
    if account:
        limiter.check(purpose + "_redeem", "email", account.email, 8)
        consumed = session.scalar(delete(EmailToken).where(*valid, EmailToken.expires_at > datetime.now(UTC)).returning(EmailToken.account_id))
        if consumed:
            return account
    raise HTTPException(400, "invalid_or_expired_token")


@lru_cache(maxsize=1)
def dummy_hash():
    return password_hash(secrets.token_urlsafe(32))


def login(session, body, request, response, config):
    account = session.scalar(select(Account).where(Account.email == body.email).with_for_update())
    valid = matches_password(account.password_hash if account else dummy_hash(), body.password.get_secret_value())
    if not valid or not account or not account.verified_at:
        raise HTTPException(401, "invalid_credentials")
    claim_guest(session, request, response, config, account.account_id)
    end_session(session, request, config)
    token = secrets.token_urlsafe(32)
    session.add(AccountSession(token_hash=digest(token), account_id=account.account_id,
                               expires_at=datetime.now(UTC) + timedelta(days=config.session_days),
                               device=request.headers.get("user-agent", "")[:160]))
    set_cookie(response, config, "session", token, config.session_days)
    return {"account_id": account.account_id, "email": account.email}


def end_session(session, request, config):
    token_hash = cookie_hash(request, config, "session")
    if token_hash:
        session.execute(delete(AccountSession).where(AccountSession.token_hash == token_hash))


def change_password(session, body, request, config, limiter):
    token_hash = cookie_hash(request, config, "session")
    active = (AccountSession.token_hash == token_hash, AccountSession.expires_at > datetime.now(UTC))
    account = session.scalar(select(Account).join(AccountSession).where(*active).with_for_update(of=Account))
    if not account or not session.scalar(select(AccountSession.account_id).where(*active).with_for_update()):
        raise HTTPException(401, "login_required")
    limiter.check("change_password", "email", account.email, 8)
    if not matches_password(account.password_hash, body.current_password.get_secret_value()):
        raise HTTPException(401, "invalid_credentials")
    replace_password(session, account, body.new_password, keep=token_hash)
    session.get(AccountSession, token_hash).last_used_at = datetime.now(UTC)


def replace_password(session, account, password, *, keep=None):
    account.password_hash = password_hash(password.get_secret_value())
    sessions = delete(AccountSession).where(AccountSession.account_id == account.account_id)
    session.execute(sessions.where(AccountSession.token_hash != keep) if keep else sessions)
    if keep:
        active = session.get(AccountSession, keep)
        active.deletion_token_hash = active.deletion_trip_digest = active.deletion_expires_at = None
    session.execute(delete(EmailToken).where(EmailToken.account_id == account.account_id, EmailToken.purpose == "reset"))
