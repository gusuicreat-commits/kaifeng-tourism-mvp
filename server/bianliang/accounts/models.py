from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, UniqueConstraint, false, func
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base


class Account(Base):
    __tablename__ = "accounts"

    account_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agreement_version: Mapped[str] = mapped_column(Text)
    consented_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # 队友测试账号（python -m bianliang.accounts.team 开通）：小汴梁不计每日次数，邮箱只作登录名、不发邮件。
    unlimited_turns: Mapped[bool] = mapped_column(server_default=false())


class EmailToken(Base):
    __tablename__ = "account_email_tokens"
    __table_args__ = (
        UniqueConstraint("account_id", "purpose"),
        CheckConstraint("purpose IN ('verify', 'reset')", name="ck_account_email_token_purpose"),
    )

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.account_id"))
    purpose: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountSession(Base):
    __tablename__ = "account_sessions"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.account_id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    device: Mapped[str] = mapped_column(Text)
    deletion_token_hash: Mapped[str | None] = mapped_column(Text)
    deletion_trip_digest: Mapped[str | None] = mapped_column(Text)
    deletion_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GuestIdentity(Base):
    __tablename__ = "guest_identities"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    guest_id: Mapped[UUID] = mapped_column(unique=True, default=uuid4)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AssistantUsage(Base):
    __tablename__ = "assistant_daily_usage"

    owner_ref: Mapped[str] = mapped_column(Text, primary_key=True)
    usage_date: Mapped[date] = mapped_column(primary_key=True)
    turns: Mapped[int]
