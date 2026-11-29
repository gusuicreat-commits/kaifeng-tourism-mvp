from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.jobs.errors import JobInterrupted
from bianliang.providers.models import ProviderSnapshot
from bianliang.workspace.models import Trip
from bianliang.providers.schemas import Capability, Outcome, Provider, ProviderResult, Source, failure
from bianliang.providers.security import redactor


def utc_now():
    return datetime.now(UTC)


class SnapshotStore:
    def __init__(self, sessions=None, *, session: Session | None = None, now: Callable = utc_now, trip_id=None, persist=True, read_cache=False):
        if sessions is None and session is None:
            raise ValueError("snapshot_session_required")
        self.sessions, self.session, self.now = sessions, session, now
        self.trip_id = trip_id
        self.persist = persist
        self.read_cache = read_cache

    @contextmanager
    def transaction(self):
        if self.session is not None:
            yield self.session
        else:
            with self.sessions.begin() as session:
                yield session

    def latest(self, provider, capability, cache_key):
        with self.transaction() as session:
            row = session.scalar(select(ProviderSnapshot).where(
                ProviderSnapshot.trip_id == self.trip_id,
                ProviderSnapshot.provider == provider, ProviderSnapshot.capability == capability,
                ProviderSnapshot.cache_key == cache_key, ProviderSnapshot.status.in_(["ok", "empty"]),
                ProviderSnapshot.valid_until > self.now(),
            ).order_by(ProviderSnapshot.fetched_at.desc(), ProviderSnapshot.snapshot_id.desc()).limit(1))
            return self.fields(row) if row else None

    @staticmethod
    def fields(row):
        return {name: getattr(row, name) for name in
                ("provider", "capability", "params", "status", "data", "error", "fetched_at", "valid_until", "snapshot_id")}

    def query(self, provider: Provider, capability: Capability, params: dict, source: Source,
              ttl: timedelta, fetch: Callable[[], Outcome], *, configured: bool = True,
              cache_params: dict | None = None, persist: bool = True) -> ProviderResult:
        persist = persist and self.persist
        params = redactor.clean(params)
        cache_inputs = params if cache_params is None else redactor.clean(cache_params)
        cache_key = sha256(json.dumps(cache_inputs, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()).hexdigest()
        cached = self.latest(provider, capability, cache_key) if configured and (persist or self.read_cache) else None
        if cached:
            return self.result(cached, source, True)
        outcome = fetch() if configured else failure("not_configured", "not_configured")
        fetched_at = self.now()
        snapshot_id = uuid4()
        data = redactor.clean(outcome.data) if outcome.status == "ok" else None
        if capability == "route" and data is not None:
            for estimate in data["modes"].values():
                estimate["source_ref"] = str(snapshot_id)
        row = ProviderSnapshot(
            trip_id=self.trip_id,
            snapshot_id=snapshot_id, provider=provider, capability=capability, cache_key=cache_key,
            params=params, status=outcome.status, data=data,
            error=redactor.clean(outcome.error.model_dump()) if outcome.error else None, fetched_at=fetched_at,
            valid_until=fetched_at + ttl if outcome.status in ("ok", "empty") and ttl.total_seconds() > 0 else None,
        )
        if not persist:
            return self.result(self.fields(row), source, False)
        with self.transaction() as session:
            if self.trip_id and session.scalar(select(Trip.trip_id).where(Trip.trip_id == self.trip_id)
                                               .with_for_update(read=True, key_share=True)) is None:
                raise JobInterrupted()
            session.add(row)
            session.flush()
            fields = self.fields(row)
        return self.result(fields, source, False)

    @staticmethod
    def result(fields, source, cached):
        reason = "coordinate_unavailable" if fields["status"] == "empty" and fields["error"] and fields["error"]["code"] == "coordinate_unavailable" else None
        return ProviderResult(**fields, source=source, from_cache=cached, reason=reason)
