from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from bianliang.accounts import schemas, service
from bianliang.accounts import purge
from bianliang.accounts.identity import Config, Database, check_csrf, clear_cookie, touch_session
from bianliang.accounts.mail import DevelopmentMailbox, Mailer, create_mailer, deliver_mail, log_mail_failure
from bianliang.accounts.models import Account
from bianliang.accounts.security import RateLimiter
from bianliang.workspace.api import transaction

def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/v2/auth", tags=["account"], dependencies=[Depends(check_csrf), Depends(private_response)])


def get_mailer(config: Config) -> Mailer:
    return create_mailer(config)


@lru_cache(maxsize=1)
def get_limiter():
    return RateLimiter()


Mail = Annotated[Mailer, Depends(get_mailer)]
Limits = Annotated[RateLimiter, Depends(get_limiter)]


def throttle(request, limiter, action, email=None):
    limiter.check(action, "ip", request.client.host if request.client else "unknown", 40)
    if email is not None:
        limiter.check(action, "email", email, 8)


def deliver_outbox(session: Session, mailer: DevelopmentMailbox, delivery: service.IssuedLink) -> None:
    try:
        with transaction(session):
            active = session.scalar(select(Account.account_id).where(
                Account.account_id == delivery.account_id).with_for_update())
            if active is not None:
                mailer.send(delivery.mail)
    except (OSError, SQLAlchemyError) as error:
        log_mail_failure(delivery.mail, error)


def schedule_link(background: BackgroundTasks, session: Session, mailer: Mailer,
                  delivery: service.IssuedLink | None) -> None:
    if delivery is None:
        return
    if isinstance(mailer, DevelopmentMailbox):
        background.add_task(deliver_outbox, session, mailer, delivery)
    else:
        background.add_task(deliver_mail, mailer, delivery.mail)


@router.post("/register", status_code=202, response_model=schemas.Accepted)
def register(body: schemas.Registration, request: Request, session: Database, config: Config,
             mail: Mail, limits: Limits, background: BackgroundTasks):
    if not config.registration_open:
        raise HTTPException(403, "registration_closed")
    throttle(request, limits, "register", body.email)
    with transaction(session):
        delivery = service.register(session, body, config)
    schedule_link(background, session, mail, delivery)
    return {"status": "accepted"}


@router.post("/resend-verification", status_code=202, response_model=schemas.Accepted)
def resend(body: schemas.EmailAddress, request: Request, session: Database, config: Config,
           mail: Mail, limits: Limits, background: BackgroundTasks):
    throttle(request, limits, "resend", body.email)
    with transaction(session):
        delivery = service.request_link(session, body.email, "verify", config)
    schedule_link(background, session, mail, delivery)
    return {"status": "accepted"}


@router.post("/verify-email", status_code=204)
def verify_email(body: schemas.Redeem, request: Request, session: Database, limits: Limits):
    throttle(request, limits, "verify_redeem")
    with transaction(session):
        service.redeem(session, body.token, "verify", limits).verified_at = datetime.now(UTC)


@router.post("/forgot-password", status_code=202, response_model=schemas.Accepted)
def forgot(body: schemas.EmailAddress, request: Request, session: Database, config: Config,
           mail: Mail, limits: Limits, background: BackgroundTasks):
    throttle(request, limits, "forgot", body.email)
    with transaction(session):
        delivery = service.request_link(session, body.email, "reset", config)
    schedule_link(background, session, mail, delivery)
    return {"status": "accepted"}


@router.post("/reset-password", status_code=204)
def reset(body: schemas.ResetPassword, request: Request, session: Database, limits: Limits):
    throttle(request, limits, "reset_redeem")
    with transaction(session):
        account = service.redeem(session, body.token, "reset", limits)
        service.replace_password(session, account, body.new_password)


@router.post("/login", response_model=schemas.AccountView)
def login(body: schemas.Credentials, request: Request, response: Response, session: Database, config: Config, limits: Limits):
    throttle(request, limits, "login", body.email)
    with transaction(session):
        return service.login(session, body, request, response, config)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, session: Database, config: Config):
    with transaction(session):
        service.end_session(session, request, config)
    clear_cookie(response, config, "session")


@router.post("/change-password", status_code=204)
def change_password(body: schemas.ChangePassword, request: Request, session: Database, config: Config, limits: Limits):
    throttle(request, limits, "change_password")
    with transaction(session):
        service.change_password(session, body, request, config, limits)


@router.get("/options")
def options(config: Config):
    """前端据此决定是否显示注册入口。"""
    return {"registration_open": config.registration_open}


@router.get("/me", response_model=schemas.AccountView | None)
def me(request: Request, session: Database, config: Config):
    with transaction(session):
        account_id = touch_session(session, request, config)
        if account_id:
            return {"account_id": account_id, "email": session.get(Account, account_id).email}
        return None


@router.post('/me/deletion-preview')
def preview_account_deletion(body: schemas.Reauthenticate, request: Request, session: Database, config: Config, limits: Limits):
    throttle(request, limits, 'delete_account')
    with transaction(session):
        return purge.preview_account(session, request, config, body.current_password, limits)


@router.delete('/me', status_code=204)
def delete_my_account(body: schemas.ConfirmDeletion, request: Request, response: Response, session: Database, config: Config,
                      mail: Mail, limits: Limits):
    with transaction(session):
        email = purge.delete_account(session, request, config, body.confirmation_token, mail)
    limits.forget_email(email)
    clear_cookie(response, config, 'session')
