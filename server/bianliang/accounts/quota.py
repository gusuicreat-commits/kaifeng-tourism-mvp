from datetime import datetime
from functools import lru_cache
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.pool import NullPool

from bianliang.accounts.config import AccountSettings
from bianliang.accounts.models import Account, AssistantUsage
from bianliang.db import make_engine


class DailyLimitExceeded(Exception):
    def __init__(self, message, limit):
        super().__init__(message)
        self.body = {"detail": "assistant_daily_limit", "message": message, "limit": limit}


def beijing_today(now=None):
    zone = ZoneInfo("Asia/Shanghai")
    return (now.astimezone(zone) if now else datetime.now(zone)).date()


@lru_cache(maxsize=1)
def usage_engine(url):
    return make_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 3})


def count_turn(session, owner):
    if not owner.startswith(("acct:", "guest:")):
        return
    config = AccountSettings()
    guest = owner.startswith("guest:")
    if not guest and session.scalar(select(Account.unlimited_turns).where(Account.account_id == UUID(owner[5:]))):
        return
    limit = config.guest_turns if guest else config.account_turns
    if limit:
        stmt = insert(AssistantUsage).values(owner_ref=owner, usage_date=beijing_today(), turns=1)
        reservation = stmt.on_conflict_do_update(
            index_elements=[AssistantUsage.owner_ref, AssistantUsage.usage_date],
            set_={"turns": AssistantUsage.turns + 1}, where=AssistantUsage.turns < limit,
        ).returning(AssistantUsage.turns)
        with usage_engine(session.get_bind().engine.url).begin() as connection:
            allotted = connection.scalar(reservation)
        if allotted is not None:
            return
    message = "今天的小汴梁试排次数已用完，登录后可继续，也可以明天再来。" if guest else "今天的小汴梁使用次数已用完，请明天再来。"
    raise DailyLimitExceeded(message, limit)
