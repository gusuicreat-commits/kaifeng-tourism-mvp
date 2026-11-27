from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base

PROVIDERS_CHECK = "provider IN ('amap', 'qweather', 'flyai')"
CAPABILITIES_CHECK = "(provider = 'amap' AND capability IN ('route', 'poi_search', 'regeo')) OR (provider = 'qweather' AND capability = 'weather_daily') OR (provider = 'flyai' AND capability = 'hotel_search')"
STATUS_CHECK = "status IN ('ok', 'empty', 'not_configured', 'unavailable', 'timeout', 'rate_limited', 'invalid_response', 'out_of_range', 'upstream_error')"
DATA_CHECK = "(status = 'ok' AND data IS NOT NULL) OR (status <> 'ok' AND data IS NULL)"


class ProviderSnapshot(Base):
    __tablename__ = "provider_snapshots"
    __table_args__ = (
        CheckConstraint(PROVIDERS_CHECK, name="ck_provider_name"),
        CheckConstraint(CAPABILITIES_CHECK, name="ck_provider_capability"),
        CheckConstraint(STATUS_CHECK, name="ck_provider_status"),
        CheckConstraint(DATA_CHECK, name="ck_provider_data"),
    )

    snapshot_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    trip_id: Mapped[UUID | None] = mapped_column(ForeignKey('trips.trip_id', name='fk_provider_trip'), index=True)
    provider: Mapped[str] = mapped_column(Text)
    capability: Mapped[str] = mapped_column(Text)
    cache_key: Mapped[str] = mapped_column(Text)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text)
    data: Mapped[dict | list | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Index("ix_provider_cache", ProviderSnapshot.provider, ProviderSnapshot.capability,
      ProviderSnapshot.cache_key, ProviderSnapshot.fetched_at.desc())
