from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

Provider = Literal["amap", "qweather", "flyai"]
Capability = Literal["route", "poi_search", "regeo", "weather_daily", "hotel_search"]
Status = Literal["ok", "empty", "not_configured", "unavailable", "timeout", "rate_limited",
                 "invalid_response", "out_of_range", "upstream_error"]
Mode = Literal["walk", "drive", "taxi", "transit"]


class Source(BaseModel):
    name: str
    endpoint_path: str


class ProviderError(BaseModel):
    code: str
    retryable: bool


class ProviderResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Provider
    capability: Capability
    params: dict[str, Any]
    status: Status
    data: dict[str, Any] | list[dict[str, Any]] | None
    fetched_at: datetime
    valid_until: datetime | None
    source: Source
    error: ProviderError | None
    from_cache: bool
    snapshot_id: UUID
    reason: str | None = None

    @model_validator(mode="after")
    def data_matches_status(self):
        if (self.status == "ok") != (self.data is not None):
            raise ValueError("provider_data_status_mismatch")
        return self


@dataclass(frozen=True)
class Outcome:
    status: Status
    data: dict | list | None = None
    error: ProviderError | None = None


def failure(status: Status, code: str, retryable: bool = False) -> Outcome:
    return Outcome(status, error=ProviderError(code=code, retryable=retryable))
