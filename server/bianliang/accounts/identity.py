from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from bianliang.accounts.config import AccountSettings
from bianliang.accounts.models import Account, AccountSession, AssistantUsage, GuestIdentity
from bianliang.accounts.security import digest
from bianliang.db import get_session
from bianliang.workflow.models import Conversation
from bianliang.workspace.models import Trip


def get_settings() -> AccountSettings:
    return AccountSettings()


Config = Annotated[AccountSettings, Depends(get_settings)]
Database = Annotated[Session, Depends(get_session)]


def check_csrf(request: Request, config: Config):
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin")
    if request.headers.get("X-BL-CSRF") != "1" or (origin is not None and not config.origin_allowed(origin)):
        raise HTTPException(403, "csrf_failed")


def cookie_hash(request, config, kind):
    token = request.cookies.get(config.cookie_name(kind))
    return digest(token) if token else None


def set_cookie(response, config, kind, token, days):
    response.set_cookie(config.cookie_name(kind), token, max_age=days * 86400, path="/",
                        httponly=True, secure=config.secure, samesite="lax")


def clear_cookie(response, config, kind):
    response.delete_cookie(config.cookie_name(kind), path="/", httponly=True, secure=config.secure, samesite="lax")


def active_account(session, request, config, *, exclusive=False):
    token_hash = cookie_hash(request, config, "session")
    if token_hash is None:
        return None
    active = (AccountSession.token_hash == token_hash, AccountSession.expires_at > datetime.now(UTC))
    account = session.scalar(select(Account).join(AccountSession).where(*active)
                             .with_for_update(of=Account, read=not exclusive))
    if account is not None and session.scalar(update(AccountSession).where(*active)
            .values(last_used_at=datetime.now(UTC)).returning(AccountSession.account_id)):
        return account
    return None


def touch_session(session, request, config):
    account = active_account(session, request, config)
    return account.account_id if account else None


def resolve_guest(session, request, response, config):
    token_hash = cookie_hash(request, config, "guest")
    now = datetime.now(UTC)
    if token_hash:
        guest = session.scalar(select(GuestIdentity).where(
            GuestIdentity.token_hash == token_hash, GuestIdentity.expires_at > now,
            GuestIdentity.last_used_at > now - timedelta(days=config.guest_retention_days),
        ).with_for_update())
        if guest:
            guest.last_used_at = now
            guest.expires_at = now + timedelta(days=config.guest_retention_days)
            set_cookie(response, config, 'guest', request.cookies[config.cookie_name('guest')], config.guest_retention_days)
            return guest
    token = secrets.token_urlsafe(32)
    guest = GuestIdentity(token_hash=digest(token), expires_at=now + timedelta(days=config.guest_retention_days), last_used_at=now)
    session.add(guest)
    session.flush()
    set_cookie(response, config, "guest", token, config.guest_retention_days)
    return guest


def get_owner_ref(request: Request, response: Response, session: Database, config: Config) -> Iterator[str]:
    yield from resolve_owner(request, response, session, config)


def get_purge_owner(request: Request, response: Response, session: Database, config: Config) -> Iterator[str]:
    yield from resolve_owner(request, response, session, config, exclusive=True)


def get_existing_owner(request: Request, response: Response, session: Database, config: Config) -> Iterator[str]:
    yield from resolve_owner(request, response, session, config, read_only=True)


def resolve_owner(request, response, session, config, *, exclusive=False, read_only=False):
    response.headers["Cache-Control"] = "private, no-store"
    if config.legacy_header and not any(config.cookie_name(kind) in request.cookies for kind in ("guest", "session")) \
            and not (config.test_header_mixed and "X-BL-Owner" not in request.headers):
        owner = request.headers.get("X-BL-Owner", "")
        if len(owner) > 128 or owner.startswith(("acct:", "guest:")):
            raise HTTPException(422, "invalid_test_owner")
        if not owner.strip():
            raise HTTPException(401, "owner_required")
        yield owner
        return
    check_csrf(request, config)
    if read_only:
        now = datetime.now(UTC)
        account = session.scalar(select(AccountSession.account_id).where(
            AccountSession.token_hash == cookie_hash(request, config, "session"), AccountSession.expires_at > now))
        if account:
            yield f"acct:{account}"
            return
        guest = session.scalar(select(GuestIdentity.guest_id).where(
            GuestIdentity.token_hash == cookie_hash(request, config, "guest"), GuestIdentity.expires_at > now,
            GuestIdentity.last_used_at > now - timedelta(days=config.guest_retention_days)))
        if guest is None:
            raise HTTPException(404, "trip_not_found")
        yield f"guest:{guest}"
        return
    try:
        account = active_account(session, request, config, exclusive=exclusive)
        if account:
            yield f"acct:{account.account_id}"
        else:
            guest = resolve_guest(session, request, response, config)
            yield f"guest:{guest.guest_id}"
        session.commit()
    except Exception:
        session.rollback()
        raise


def claim_guest(session, request, response, config, account_id):
    token_hash = cookie_hash(request, config, "guest")
    if not token_hash:
        return
    guest_id = session.scalar(delete(GuestIdentity).where(
        GuestIdentity.token_hash == token_hash, GuestIdentity.expires_at > datetime.now(UTC),
        GuestIdentity.last_used_at > datetime.now(UTC) - timedelta(days=config.guest_retention_days),
    ).returning(GuestIdentity.guest_id))
    if guest_id:
        session.execute(delete(AssistantUsage).where(AssistantUsage.owner_ref == f'guest:{guest_id}'))
        for model in (Trip, Conversation):
            session.execute(update(model).where(model.owner_ref == f"guest:{guest_id}").values(
                owner_ref=f"acct:{account_id}", updated_at=model.updated_at))
    clear_cookie(response, config, "guest")
