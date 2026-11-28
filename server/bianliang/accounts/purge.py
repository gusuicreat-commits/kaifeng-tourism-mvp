from datetime import UTC, datetime, timedelta
import secrets
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import Text, cast, delete, func, literal, select

from bianliang.accounts.identity import active_account, cookie_hash
from bianliang.accounts.models import AccountSession, AssistantUsage, EmailToken, GuestIdentity
from bianliang.accounts.security import digest, matches_password
from bianliang.workspace.models import TravelerNote, Trip
from bianliang.workspace.purge import fingerprint, purge_owner_data


def account_and_session(session, request, config):
    account = active_account(session, request, config, exclusive=True)
    if account is None:
        raise HTTPException(401, 'login_required')
    return account, session.get(AccountSession, cookie_hash(request, config, 'session'))


def trip_set(session, owner):
    return [str(identity) for identity in session.scalars(select(Trip.trip_id).where(Trip.owner_ref == owner).order_by(Trip.trip_id))]


def preview_account(session, request, config, password, limiter):
    account, active = account_and_session(session, request, config)
    limiter.check('delete_account', 'email', account.email, 8)
    if not matches_password(account.password_hash, password.get_secret_value()):
        raise HTTPException(401, 'invalid_credentials')
    owner = f'acct:{account.account_id}'
    trips = trip_set(session, owner)
    note_count = session.scalar(select(func.count()).select_from(TravelerNote).join(Trip).where(Trip.owner_ref == owner))
    token = secrets.token_urlsafe(32)
    active.deletion_token_hash = digest(token)
    active.deletion_trip_digest = fingerprint(trips)
    active.deletion_expires_at = datetime.now(UTC) + timedelta(minutes=5)
    return {'trip_count': len(trips), 'traveler_note_count': note_count,
            'confirmation_token': token, 'expires_at': active.deletion_expires_at}


def delete_account(session, request, config, token, mailer):
    account, active = account_and_session(session, request, config)
    if not (active.deletion_expires_at and active.deletion_expires_at > datetime.now(UTC)
            and secrets.compare_digest(active.deletion_token_hash or '', digest(token.get_secret_value()))):
        raise HTTPException(403, 'deletion_confirmation_required')
    owner = f'acct:{account.account_id}'
    if active.deletion_trip_digest != fingerprint(trip_set(session, owner)):
        raise HTTPException(409, 'deletion_preview_changed')
    purge_owner_data(session, owner)
    session.execute(delete(AssistantUsage).where(AssistantUsage.owner_ref == owner))
    for model in (AccountSession, EmailToken):
        session.execute(delete(model).where(model.account_id == account.account_id))
    session.delete(account)
    mailer.erase_recipient(account.email)
    return account.email


def purge_inactive_guests(sessions, retention_days, *, now=None):
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    removed = 0
    while True:
        with sessions.begin() as session:
            guest = session.scalar(select(GuestIdentity).where(GuestIdentity.last_used_at <= cutoff)
                                   .order_by(GuestIdentity.last_used_at, GuestIdentity.guest_id).limit(1)
                                   .with_for_update(skip_locked=True))
            if guest is None:
                known_guest = select(GuestIdentity.guest_id).where(
                    literal('guest:') + cast(GuestIdentity.guest_id, Text) == AssistantUsage.owner_ref)
                session.execute(delete(AssistantUsage).where(AssistantUsage.owner_ref.startswith('guest:'),
                    AssistantUsage.usage_date < cutoff.astimezone(ZoneInfo('Asia/Shanghai')).date(), ~known_guest.exists()))
                return removed
            owner = f'guest:{guest.guest_id}'
            purge_owner_data(session, owner)
            session.execute(delete(AssistantUsage).where(AssistantUsage.owner_ref == owner))
            session.delete(guest)
            removed += 1
