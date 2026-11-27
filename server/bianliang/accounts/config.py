import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from bianliang.config import enabled


def header_mixed() -> bool:
    return os.getenv("BL_TEST_OWNER_HEADER", "").strip().lower() == "mixed"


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
        loopback = {"localhost", "127.0.0.1"}
        mine, theirs = urlsplit(self.origin), urlsplit(origin)
        return (mine.hostname in loopback and theirs.hostname in loopback
                and mine.scheme == theirs.scheme and mine.port == theirs.port)

    @property
    def secure(self) -> bool:
        return self.environment == "production"

    @property
    def legacy_header(self) -> bool:
        return self.test_header and not self.secure

    def cookie_name(self, kind: str) -> str:
        return ("__Host-" if self.secure else "") + "bl_" + kind
