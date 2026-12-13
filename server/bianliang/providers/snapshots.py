from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from uuid import uuid4

from sqlalchemy import Text, any_, cast, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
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
        self._prefetched_routes = {}
        self._prefetched_keys = set()
        self.trip_route_hits = 0
        self.public_route_hits = 0

    @contextmanager
    def transaction(self):
        if self.session is not None:
            yield self.session
        else:
            with self.sessions.begin() as session:
                yield session

    @staticmethod
    def cache_key(params):
        return sha256(json.dumps(redactor.clean(params), sort_keys=True, ensure_ascii=True, allow_nan=False).encode()).hexdigest()

    def cache_rows(self, provider, capability):
        return select(ProviderSnapshot).where(
            ProviderSnapshot.provider == provider, ProviderSnapshot.capability == capability,
            ProviderSnapshot.status.in_(["ok", "empty"]), ProviderSnapshot.valid_until > self.now(),
        ).order_by(ProviderSnapshot.fetched_at.desc(), ProviderSnapshot.snapshot_id.desc())

    def prefetch_routes(self, keys):
        self._prefetched_routes.clear()
        self._prefetched_keys = set()
        if not keys or not (self.persist or self.read_cache):
            return
        # Keys checked in this batch: one with nothing usable is fetched without asking the database again.
        self._prefetched_keys = set(keys)
        all_keys = {key for key, _ in keys}
        public_keys = {key for key, public in keys if public}
        visible = ProviderSnapshot.trip_id == self.trip_id
        if public_keys:
            visible = or_(visible, ProviderSnapshot.trip_id.is_(None) &
                          (ProviderSnapshot.cache_key == any_(cast(list(public_keys), ARRAY(Text)))))
        statement = self.cache_rows("amap", "route").where(
            ProviderSnapshot.cache_key == any_(cast(list(all_keys), ARRAY(Text))), visible)
        with self.transaction() as session:
            for row in session.scalars(statement):
                # One coordinate key may be needed both as a catalog leg and as a private leg.
                for public in (False, True):
                    lookup = (row.cache_key, public)
                    if (lookup in keys and lookup not in self._prefetched_routes
                            and (row.trip_id is not None or self.trip_id is None or public)):
                        self._prefetched_routes[lookup] = row.trip_id, self.fields(row)

    def latest(self, provider, capability, cache_key, *, public=False):
        cached = None
        if provider == "amap" and capability == "route":
            cached = self._prefetched_routes.get((cache_key, public))
            if cached is None and (cache_key, public) in self._prefetched_keys:
                return None
        if cached is None or cached[1]["valid_until"] <= self.now():
            visible = ProviderSnapshot.trip_id == self.trip_id
            if public:
                visible = or_(visible, ProviderSnapshot.trip_id.is_(None))
            with self.transaction() as session:
                row = session.scalar(self.cache_rows(provider, capability).where(
                    visible, ProviderSnapshot.cache_key == cache_key).limit(1))
                if row is None:
                    return None
                cached = row.trip_id, self.fields(row)
        owner, fields = cached
        if capability == "route":
            if owner is None:
                self.public_route_hits += 1
            else:
                self.trip_route_hits += 1
        return fields

    @staticmethod
    def fields(row):
        return {name: getattr(row, name) for name in
                ("provider", "capability", "params", "status", "data", "error", "fetched_at", "valid_until", "snapshot_id")}

    def query(self, provider: Provider, capability: Capability, params: dict, source: Source,
              ttl: timedelta, fetch: Callable[[], Outcome], *, configured: bool = True,
              cache_params: dict | None = None, persist: bool = True, public: bool = False) -> ProviderResult:
        persist = persist and self.persist
        cache_key = self.cache_key(params if cache_params is None else cache_params)
        params = redactor.clean(params)
        cached = self.latest(provider, capability, cache_key, public=public) if configured and (persist or self.read_cache) else None
        if cached:
            return self.result(cached, source, True)
        outcome = fetch() if configured else failure("not_configured", "not_configured")
        fetched_at = self.now()
        snapshot_id = uuid4()
        data = redactor.clean(outcome.data) if outcome.status == "ok" else None
        if capability == "route" and data is not None:
            for estimate in data["modes"].values():
                estimate["source_ref"] = str(snapshot_id)
        valid_until = fetched_at + ttl if outcome.status in ("ok", "empty") and ttl.total_seconds() > 0 else None
        # Only a reusable answer is shared. A failure stays with the trip that hit it, to be checked and deleted with it.
        # The public transit endpoint has no trip to own a failed or unusable quote.
        if public and capability == "route" and params.get("mode") == "transit" and self.trip_id is None and valid_until is None:
            persist = False
        public = public and valid_until is not None
        row = ProviderSnapshot(
            trip_id=None if public else self.trip_id,
            snapshot_id=snapshot_id, provider=provider, capability=capability, cache_key=cache_key,
            params=params, status=outcome.status, data=data,
            error=redactor.clean(outcome.error.model_dump()) if outcome.error else None, fetched_at=fetched_at,
            valid_until=valid_until,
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
        if capability == "route" and fields["valid_until"] is not None:
            # The new quote is the latest for the lookups that can see it: a public one only for public legs, one
            # owned by this trip for this trip's legs too.
            entry = None if public else self.trip_id, fields
            self._prefetched_routes[(cache_key, True)] = entry
            if not public:
                self._prefetched_routes[(cache_key, False)] = entry
        return self.result(fields, source, False)

    @staticmethod
    def result(fields, source, cached):
        reason = "coordinate_unavailable" if fields["status"] == "empty" and fields["error"] and fields["error"]["code"] == "coordinate_unavailable" else None
        return ProviderResult(**fields, source=source, from_cache=cached, reason=reason)
