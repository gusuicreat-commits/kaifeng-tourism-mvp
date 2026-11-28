from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from html import escape
import json
import logging
import os
from pathlib import Path
import smtplib
import ssl
import tempfile
from time import sleep
from typing import Literal, Protocol
from uuid import uuid4

from bianliang.accounts.config import AccountSettings, SMTPSettings, mail_backend, mailbox_address


logger = logging.getLogger(__name__)
LinkPurpose = Literal["verify", "reset"]


@dataclass(frozen=True, repr=False)
class AccountMail:
    recipient: str
    purpose: Literal["verify", "reset", "check"]
    link: str = ""


class MailDeliveryError(Exception):
    def __init__(self, reason: str, *, code: int | None = None, retryable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.retryable = retryable


FAILURE_MESSAGES = {
    "authentication": "发信账号或授权码不对",
    "connection": "无法连接 SMTP 服务或连接中断",
    "certificate": "SMTP 证书校验失败",
    "tls": "无法建立 SMTP 加密连接",
    "rejected": "SMTP 服务拒绝发信",
    "recipient": "收件邮箱格式无效",
    "delivery": "邮件发送失败",
}


class Mailer(Protocol):
    def send(self, mail: AccountMail) -> None: ...
    def erase_recipient(self, recipient: str) -> None: ...


def create_mailer(config: AccountSettings) -> Mailer:
    if mail_backend(config.environment) == "smtp":
        return SMTPMailer(SMTPSettings.from_env())
    return DevelopmentMailbox(config.outbox)


def deliver_mail(mailer: Mailer, mail: AccountMail) -> None:
    try:
        mailer.send(mail)
    except Exception as error:
        log_mail_failure(mail, error)


def log_mail_failure(mail: AccountMail, error: Exception) -> None:
    failure = error if isinstance(error, MailDeliveryError) else MailDeliveryError("delivery")
    logger.warning("account_mail_failed purpose=%s reason=%s smtp_code=%s (%s)",
                   mail.purpose, failure.reason, failure.code, FAILURE_MESSAGES[failure.reason])


class DevelopmentMailbox:
    def __init__(self, directory: Path):
        self.directory = directory

    def erase_recipient(self, recipient: str) -> None:
        for path in self.directory.glob('*.json'):
            try:
                if not path.is_symlink() and json.loads(path.read_text(encoding='utf-8')).get('to') == recipient:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue

    def send(self, mail: AccountMail) -> None:
        if mail.purpose == "verify":
            subject, body = "验证汴梁游记注册邮箱", "请在 24 小时内打开链接，确认注册邮箱。"
        else:
            subject, body = "重设汴梁游记密码", "请在 30 分钟内打开链接，设置新密码。"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, encoding="utf-8", delete_on_close=False) as file:
            json.dump({"to": mail.recipient, "subject": subject, "body": f"{body}\n{mail.link}", "link": mail.link},
                      file, ensure_ascii=False)
            file.close()
            os.link(file.name, self.directory / f"{uuid4()}.json")


def format_message(settings: SMTPSettings, mail: AccountMail) -> EmailMessage:
    try:
        recipient = mailbox_address(mail.recipient)
    except ValueError:
        raise MailDeliveryError("recipient") from None

    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = recipient
    message["Date"] = format_datetime(datetime.now(UTC))
    message["Message-ID"] = make_msgid(domain=settings.sender.domain.encode("idna").decode("ascii"))
    if mail.purpose == "check":
        message["Subject"] = "【汴梁游记】发信自检"
        message.set_content("这是一封汴梁游记的 SMTP 自检邮件。你可以直接删除。")
        return message

    if mail.purpose == "verify":
        subject, button = "请验证你的邮箱", "验证邮箱"
        instructions = "请在 24 小时内验证邮箱。"
        notice = "如果不是你本人注册，请忽略这封邮件。"
    else:
        subject, button = "重设密码", "设置新密码"
        instructions = "请在 30 分钟内设置新密码。"
        notice = "如果不是你本人操作，请忽略，你的密码不会改变。"
    message["Subject"] = f"【汴梁游记】{subject}"
    message.set_content(f"{instructions}\n\n{button}：\n{mail.link}\n\n{notice}")
    link = escape(mail.link, quote=True)
    message.add_alternative(
        '<div style="font-family:sans-serif;color:#231e1b;max-width:36em">'
        f'<p>{instructions}</p><p><a href="{link}" style="display:inline-block;padding:10px 18px;'
        f'background:#6a2c35;color:#fff;border-radius:6px;text-decoration:none">{button}</a></p>'
        f'<p>也可以复制完整链接：<br><span style="overflow-wrap:anywhere">{link}</span></p><p>{notice}</p></div>',
        subtype="html",
    )
    return message


def smtp_failure(error: OSError) -> MailDeliveryError:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return MailDeliveryError("authentication", code=error.smtp_code)
    if isinstance(error, ssl.SSLCertVerificationError):
        return MailDeliveryError("certificate")
    if isinstance(error, ssl.SSLError):
        return MailDeliveryError("tls")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        code, _ = next(iter(error.recipients.values()))
    elif isinstance(error, smtplib.SMTPResponseException):
        code = error.smtp_code
    elif isinstance(error, smtplib.SMTPException) and not isinstance(error, smtplib.SMTPServerDisconnected):
        return MailDeliveryError("rejected")
    else:
        return MailDeliveryError("connection", retryable=True)
    return MailDeliveryError("rejected", code=code, retryable=400 <= code < 500)


class SMTPMailer:
    def __init__(self, settings: SMTPSettings):
        self.settings = settings

    def erase_recipient(self, recipient: str) -> None:
        """Already delivered email cannot be recalled."""

    def send(self, mail: AccountMail) -> None:
        message = format_message(self.settings, mail)
        context = ssl.create_default_context()
        for attempt in range(3):
            try:
                self.send_once(message, context)
                return
            except OSError as error:
                failure = smtp_failure(error)
                if not failure.retryable or attempt == 2:
                    raise failure from None
            sleep(attempt + 1)

    def send_once(self, message: EmailMessage, context: ssl.SSLContext) -> None:
        settings = self.settings
        if settings.security == "ssl":
            client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=settings.timeout, context=context)
        else:
            client = smtplib.SMTP(settings.host, settings.port, timeout=settings.timeout)
        try:
            if settings.security == "starttls":
                client.starttls(context=context)
            client.login(settings.username, settings.password)
            client.send_message(message)
        finally:
            with suppress(OSError):
                client.close()
