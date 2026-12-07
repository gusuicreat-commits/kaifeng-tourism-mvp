from dataclasses import dataclass, field
from email.errors import HeaderParseError
from email.headerregistry import Address
import math
import os
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from bianliang.config import enabled


def header_mixed() -> bool:
    return os.getenv("BL_TEST_OWNER_HEADER", "").strip().lower() == "mixed"


class MailConfigurationError(ValueError):
    pass


def mailbox_address(value: str) -> Address:
    if len(value) > 254 or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError("invalid mailbox address")
    try:
        address = Address(addr_spec=value)
    except HeaderParseError:
        raise ValueError("invalid mailbox address") from None
    label = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    if (not address.username or address.addr_spec != value
            or not re.fullmatch(rf"{label}(?:\.{label})+", address.domain.encode("idna").decode("ascii"))):
        raise ValueError("invalid mailbox address")
    return address


def mail_backend(environment: str) -> Literal["outbox", "smtp"]:
    backend = os.getenv("BL_MAIL_BACKEND", "outbox")
    if environment == "production" and backend != "smtp":
        raise MailConfigurationError("BL_MAIL_BACKEND must be smtp when BL_AUTH_ENV=production")
    if backend not in {"outbox", "smtp"}:
        raise MailConfigurationError("BL_MAIL_BACKEND must be outbox or smtp")
    return backend


@dataclass(frozen=True)
class SMTPSettings:
    host: str
    port: int
    security: Literal["ssl", "starttls"]
    username: str
    password: str = field(repr=False)
    sender: Address
    timeout: float

    @classmethod
    def from_env(cls):
        required = {name: os.getenv(name, "") for name in (
            "BL_SMTP_HOST", "BL_SMTP_USERNAME", "BL_SMTP_PASSWORD", "BL_MAIL_FROM",
        )}
        missing = [name for name, value in required.items() if not value.strip()]
        if missing:
            raise MailConfigurationError(f"Missing SMTP configuration: {', '.join(missing)}")

        security = os.getenv("BL_SMTP_SECURITY", "ssl")
        if security not in {"ssl", "starttls"}:
            raise MailConfigurationError("BL_SMTP_SECURITY must be ssl or starttls")
        try:
            port = int(os.getenv("BL_SMTP_PORT", "465"))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            raise MailConfigurationError("BL_SMTP_PORT must be an integer between 1 and 65535") from None
        try:
            timeout = float(os.getenv("BL_SMTP_TIMEOUT", "10"))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError
        except ValueError:
            raise MailConfigurationError("BL_SMTP_TIMEOUT must be a finite positive number of seconds") from None
        try:
            mailbox = mailbox_address(required["BL_MAIL_FROM"])
        except ValueError:
            raise MailConfigurationError("BL_MAIL_FROM must be a single valid email address") from None
        try:
            name = os.getenv("BL_MAIL_FROM_NAME", "汴梁智游")
            if re.search(r"[\x00-\x1f\x7f]", name):
                raise ValueError
            sender = Address(display_name=name, username=mailbox.username, domain=mailbox.domain)
        except ValueError:
            raise MailConfigurationError("BL_MAIL_FROM_NAME must not contain control characters") from None

        return cls(required["BL_SMTP_HOST"].strip(), port, security, required["BL_SMTP_USERNAME"].strip(),
                   required["BL_SMTP_PASSWORD"], sender, timeout)


def lan_origin(origin, configured):
    """局域网演示（仅 HTTP）：换了网络 IP 会变，同端口的内网 IP 或 .local 都视为本机前端，不用重启。"""
    import ipaddress

    theirs, mine = urlsplit(origin.lower()), urlsplit(configured.lower())
    if theirs.scheme != "http" or theirs.port != mine.port or not theirs.hostname:
        return False
    if theirs.hostname.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(theirs.hostname)
    except ValueError:
        return False
    return address.is_private and not address.is_loopback


def tunnel_origin(origin):
    """临时公网测试（Cloudflare Quick Tunnel）：地址每次随机，只认 https 的 *.trycloudflare.com，不用重启。"""
    theirs = urlsplit(origin.lower())
    return (theirs.scheme == "https" and theirs.port is None and bool(theirs.hostname)
            and theirs.hostname.endswith(".trycloudflare.com"))


class AccountSettings(BaseModel):
    environment: Literal["production", "development", "test"] = Field(
        default_factory=lambda: os.getenv("BL_AUTH_ENV", "production"), validate_default=True)
    test_header: bool = Field(default_factory=lambda: enabled("BL_TEST_OWNER_HEADER") or header_mixed())
    # 浏览器端到端测试用：带 X-BL-Owner 的请求走旧测试身份，不带的照常走 Cookie（游客 / 账号），两条路同一服务里都能测。
    test_header_mixed: bool = Field(default_factory=lambda: header_mixed())
    origin: str = Field(default_factory=lambda data: os.getenv("BL_PUBLIC_BASE_URL",
        "https://localhost:5178" if data["environment"] == "production" else "http://localhost:5178"), validate_default=True)
    outbox: Path = Field(default_factory=lambda: Path(os.getenv("BL_MAIL_OUTBOX", Path(__file__).resolve().parents[3] / ".runtime/outbox")))
    session_days: int = Field(default_factory=lambda: int(os.getenv("BL_SESSION_DAYS", "30")), gt=0, validate_default=True)
    guest_retention_days: int = Field(default_factory=lambda: int(os.getenv("BL_GUEST_RETENTION_DAYS", "30")), gt=0, validate_default=True)
    guest_turns: int = Field(default_factory=lambda: int(os.getenv("BL_GUEST_DAILY_TURNS", "6")), ge=0, validate_default=True)
    account_turns: int = Field(default_factory=lambda: int(os.getenv("BL_ACCOUNT_DAILY_TURNS", "40")), ge=0, validate_default=True)
    # BL_REGISTRATION=closed 时关闭注册（已有账号照常登录，游客照常使用）。
    # 本机开发 / 局域网演示时另外放行的前端源（逗号分隔），如 http://电脑名.local:5178；HTTPS 正式环境不生效。
    extra_origins: tuple[str, ...] = Field(default_factory=lambda: tuple(
        item.strip().rstrip("/").lower() for item in os.getenv("BL_EXTRA_ORIGINS", "").split(",") if item.strip()))
    registration_open: bool = Field(default_factory=lambda: os.getenv("BL_REGISTRATION", "open").strip().lower() != "closed")

    @field_validator("origin")
    @classmethod
    def origin_only(cls, value: str, info: ValidationInfo) -> str:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.path not in {"", "/"} or parts.query or parts.fragment):
            raise ValueError("BL_PUBLIC_BASE_URL requires an absolute origin")
        if info.data.get("environment") == "production" and parts.scheme != "https":
            raise ValueError("BL_PUBLIC_BASE_URL requires HTTPS in production")
        return value.rstrip("/")

    def origin_allowed(self, origin: str) -> bool:
        """正式环境只认配置的前端源；本机开发时 localhost 与 127.0.0.1 同端口视为同一个前端。"""
        if origin == self.origin:
            return True
        if self.secure:
            return False
        if origin.rstrip("/").lower() in self.extra_origins:
            return True
        if "lan" in self.extra_origins and lan_origin(origin, self.origin):
            return True
        if "tunnel" in self.extra_origins and tunnel_origin(origin):
            return True
        loopback = {"localhost", "127.0.0.1"}
        mine, theirs = urlsplit(self.origin), urlsplit(origin)
        return (mine.hostname in loopback and theirs.hostname in loopback
                and mine.scheme == theirs.scheme and mine.port == theirs.port)

    @property
    def secure(self) -> bool:
        """正式环境，或网址本身是 HTTPS（如没有发信邮箱时用公网 IP + 证书试用）：Cookie 只走加密连接，只认配置的前端源。"""
        return self.environment == "production" or urlsplit(self.origin).scheme == "https"

    @property
    def legacy_header(self) -> bool:
        return self.test_header and not self.secure

    def cookie_name(self, kind: str) -> str:
        return ("__Host-" if self.secure else "") + "bl_" + kind
