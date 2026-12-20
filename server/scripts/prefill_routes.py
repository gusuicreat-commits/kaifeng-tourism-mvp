"""Pre-fill shared Amap route snapshots between catalog places and the two railway stations."""

import argparse
import sys
from dataclasses import dataclass
from hashlib import sha256
from datetime import datetime, time, timedelta
from time import monotonic, sleep as default_sleep
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select

from bianliang.config import Settings
from bianliang.content.models import Place
from bianliang.db import SessionLocal
from bianliang.jobs.models import PlanningJob
from bianliang.jobs.state import ACTIVE as ACTIVE_PLANNING_STATUSES
from bianliang.planner.contract import Location
from bianliang.planning.facts import json_value, load_facts
from bianliang.planning.transfers import distance_m
from bianliang.providers.amap import (PUBLIC_STATION_POINTS, PUBLIC_STATIONS, AmapProvider, point_text,
                                      route_parameters, route_points)
from bianliang.providers.models import ProviderSnapshot
from bianliang.providers.schemas import Outcome
from bianliang.providers.snapshots import SnapshotStore, utc_now

QUERY_TIME = time(12)
WALK_LIMIT_METERS = 3000
DAILY_QUOTA_CODES = frozenset({"10003", "10044"})
MAX_CONSECUTIVE_NON_OK = 20
DEFAULT_REFRESH_WITHIN_DAYS = 1
DEFAULT_MAX_QUERIES = 12000
# 2026-11-30 the key served 21,506 Amap queries in one day without a quota
# error; the run stops once the day's total reaches this, leaving the rest to visitors.
DEFAULT_DAILY_BUDGET = 15000
# Taxi times are sampled at the query moment, so runs end before the evening peak.
DEFAULT_STOP_AT = time(17)
SNAPSHOT_BATCH_SIZE = 500
PLANNER_ACTIVITY_WINDOW = timedelta(minutes=10)
PLANNER_CHECK_INTERVAL_SECONDS = 1.0
PLANNER_YIELD_SECONDS = 5
# Counting the day's queries scans the snapshot table, so it is redone after
# every yield to planners (whose queries land meanwhile) and every so many sends.
BUDGET_RECOUNT_EVERY = 200


@dataclass(frozen=True)
class RouteTask:
    origin: Location
    destination: Location
    mode: str
    cache_key: str


@dataclass
class PrefillResult:
    places: int
    pairs: int
    taxi: int = 0
    walk: int = 0
    skipped: int = 0
    failed: int = 0
    sent: int = 0
    ok: int = 0
    waited: int = 0
    elapsed: float = 0.0
    stop_reason: str | None = None
    paused_reason: str | None = None


class _SkipTask(Exception):
    """The leg stopped qualifying while the run waited; nothing is sent."""


class _StopRun(Exception):
    """The run's time window or the day's query budget ran out; the rest waits for the next run."""


class _RefreshSnapshotStore(SnapshotStore):
    def latest(self, provider, capability, cache_key, *, public=False):
        return None


class _PrefillAmapProvider(AmapProvider):
    sent = 0
    limit = DEFAULT_MAX_QUERIES
    check = None

    def request_once(self, path, params, *, before_send=None):
        def ready():
            if before_send is not None:
                before_send()
            # Re-checked right before every send, retries included: the run may have
            # waited for planners long enough for the place or the cache to change.
            if self.check is not None:
                self.check()
            # Every real request, retries included, counts against --max-queries.
            self.sent += 1

        outcome = super().request_once(path, params, before_send=ready)
        if (isinstance(outcome, Outcome) and outcome.status == "rate_limited"
                and outcome.error is not None
                and (outcome.error.code in DAILY_QUOTA_CODES or self.sent >= self.limit)):
            return Outcome(outcome.status, outcome.data,
                           outcome.error.model_copy(update={"retryable": False}))
        return outcome


class _PlannerGate:
    def __init__(self, sessions, *, clock, sleep, deadline=None):
        self.sessions = sessions
        self.clock = clock
        self.sleep = sleep
        self.deadline = deadline
        self.waited = 0
        self.last_clear_at = None
        self.yielded = False

    def check_deadline(self):
        if self.deadline is not None and self.clock() >= self.deadline:
            raise _StopRun(f"已到 {self.deadline:%H:%M}，剩下的下次再查")

    def _has_active_job(self) -> bool:
        cutoff = self.clock() - PLANNER_ACTIVITY_WINDOW
        with self.sessions() as session:
            job_id = session.scalar(
                select(PlanningJob.job_id).where(
                    PlanningJob.status.in_(ACTIVE_PLANNING_STATUSES),
                    PlanningJob.updated_at > cutoff,
                ).limit(1)
            )
        return job_id is not None

    def wait(self):
        now = monotonic()
        if (self.last_clear_at is not None
                and now - self.last_clear_at < PLANNER_CHECK_INTERVAL_SECONDS):
            return
        self.check_deadline()
        while self._has_active_job():
            self.sleep(PLANNER_YIELD_SECONDS)
            self.waited += PLANNER_YIELD_SECONDS
            self.yielded = True
            self.last_clear_at = None
            self.check_deadline()
        self.last_clear_at = monotonic()


class _DailyBudget:
    """Stops the run before the day's Amap queries, visitors' included, reach the budget."""

    def __init__(self, sessions, day, zone, limit):
        self.sessions, self.day, self.zone, self.limit = sessions, day, zone, limit
        self.used = None
        self.counted_at = 0

    def check(self, provider, gate, persisted):
        if self.used is None or gate.yielded or provider.sent - self.counted_at >= BUDGET_RECOUNT_EVERY:
            # Failed prefill queries are not stored, so they are added on top of the table count.
            self.used = amap_queries_today(self.sessions, self.day, self.zone) + provider.sent - persisted
            self.counted_at = provider.sent
            gate.yielded = False
        used = self.used + provider.sent - self.counted_at
        if used >= self.limit:
            raise _StopRun(f"今天高德已查 {used} 次，到 --daily-budget {self.limit}，剩下的下次再查")


def load_locations(sessions) -> list[Location]:
    with sessions() as session:
        rows = load_facts(session).get("place", {})
    locations, points = [], set()
    for place_id, row in sorted(rows.items()):
        # Withdrawn or draft places never send their coordinates out.
        if row.get("publish_status") != "published":
            continue
        if row.get("longitude") is None or row.get("latitude") is None:
            continue
        location = Location(
            loc_id=f"place:{place_id}",
            place_id=place_id,
            label=row.get("name") or place_id,
            lon=row.get("longitude"),
            lat=row.get("latitude"),
            coordinate_system=row.get("coordinate_system") or "unknown",
        )
        point, _, public = route_points(location, location)
        if point is not None and public:
            locations.append(location)
            points.add(point_text(point))
    # The catalog has both stations as published places at these very points (kf_station, kf_north_station), so their
    # legs are already the same cache entries. A station is added only when no published place has its point, so it
    # is not counted twice or routed to itself.
    return locations + [station for station in PUBLIC_STATIONS
                        if point_text((station.lon, station.lat)) not in points]


def build_route_tasks(locations: list[Location], day) -> tuple[int, list[RouteTask]]:
    pairs = 0
    tasks = []
    seen_keys = set()
    for origin in locations:
        for destination in locations:
            if origin.loc_id == destination.loc_id:
                continue
            first, second, public = route_points(origin, destination, PUBLIC_STATION_POINTS)
            if first is None or second is None or not public:
                continue
            pairs += 1
            modes = ["taxi"]
            if distance_m(first, second) <= WALK_LIMIT_METERS:
                modes.append("walk")
            for mode in modes:
                _, cache_params, _ = route_parameters(
                    first, second, mode, day, QUERY_TIME, public=True
                )
                cache_key = SnapshotStore.cache_key(cache_params)
                if cache_key in seen_keys:
                    continue
                seen_keys.add(cache_key)
                tasks.append(RouteTask(origin, destination, mode, cache_key))
    return pairs, tasks


def shared_route_rows():
    return select(ProviderSnapshot.cache_key, ProviderSnapshot.fetched_at, ProviderSnapshot.valid_until).where(
        ProviderSnapshot.provider == "amap", ProviderSnapshot.capability == "route",
        ProviderSnapshot.trip_id.is_(None), ProviderSnapshot.status.in_(["ok", "empty"]),
        ProviderSnapshot.valid_until.is_not(None),
    )


def shared_route_history(sessions, cache_keys):
    """Last fetch time and latest expiry of shared snapshots per cache key, expired ones included."""
    keys = sorted(set(cache_keys))
    fetched, until = {}, {}
    with sessions() as session:
        for offset in range(0, len(keys), SNAPSHOT_BATCH_SIZE):
            batch = keys[offset:offset + SNAPSHOT_BATCH_SIZE]
            for key, fetched_at, valid_until in session.execute(
                    shared_route_rows().where(ProviderSnapshot.cache_key.in_(batch))):
                fetched[key] = max(fetched.get(key, fetched_at), fetched_at)
                until[key] = max(until.get(key, valid_until), valid_until)
    return fetched, until


def amap_queries_today(sessions, day, zone):
    start = datetime.combine(day, time(0), zone)
    with sessions() as session:
        return session.scalar(select(func.count()).select_from(ProviderSnapshot).where(
            ProviderSnapshot.provider == "amap", ProviderSnapshot.fetched_at >= start,
        )) or 0


def task_check(sessions, task, cutoff):
    def check():
        with sessions() as session:
            for location in (task.origin, task.destination):
                if location.place_id is None:  # A fixed station point, not a catalog row
                    continue
                place = session.get(Place, location.place_id)
                if (place is None or place.publish_status != "published"
                        or json_value(place.longitude) != location.lon
                        or json_value(place.latitude) != location.lat
                        or (place.coordinate_system or "unknown") != location.coordinate_system):
                    raise _SkipTask("place_changed")
            fresh = session.scalar(shared_route_rows().with_only_columns(ProviderSnapshot.cache_key).where(
                ProviderSnapshot.cache_key == task.cache_key, ProviderSnapshot.valid_until > cutoff,
            ).limit(1))
            if fresh is not None:
                raise _SkipTask("fresh")
    return check


def run_prefill(sessions, settings, client, *, clock=utc_now, dry_run=False,
                refresh_within_days=DEFAULT_REFRESH_WITHIN_DAYS,
                max_queries=DEFAULT_MAX_QUERIES, daily_budget=DEFAULT_DAILY_BUDGET,
                stop_at=DEFAULT_STOP_AT, sleep=default_sleep) -> PrefillResult:
    started = monotonic()
    checked_at = clock()
    zone = ZoneInfo(settings.timezone)
    day = checked_at.astimezone(zone).date()
    locations = load_locations(sessions)
    pairs, tasks = build_route_tasks(locations, day)
    fetched, until = shared_route_history(sessions, [task.cache_key for task in tasks])
    cutoff = checked_at + timedelta(days=refresh_within_days)
    fresh = {key for key, value in until.items() if value > cutoff}
    # Never-queried legs go first, in an order that changes daily so one failing
    # place cannot stop every run at the same spot; then the longest unrefreshed.
    tasks = sorted(tasks, key=lambda task: (
        task.cache_key in fetched, fetched.get(task.cache_key, checked_at),
        sha256(f"{day}:{task.cache_key}".encode()).hexdigest(),
    ))
    result = PrefillResult(places=len(locations), pairs=pairs)

    if dry_run:
        for task in tasks:
            if task.cache_key in fresh:
                result.skipped += 1
            elif task.mode == "taxi":
                result.taxi += 1
            else:
                result.walk += 1
        result.elapsed = monotonic() - started
        return result

    deadline = None
    if stop_at is not None:
        deadline = datetime.combine(day, stop_at, zone)
    budget = _DailyBudget(sessions, day, zone, daily_budget)
    store = _RefreshSnapshotStore(sessions=sessions, now=clock)
    provider = _PrefillAmapProvider(store, client, settings)
    provider.limit = max_queries
    planner_gate = _PlannerGate(sessions, clock=clock, sleep=sleep, deadline=deadline)
    persisted = 0
    consecutive_non_ok = 0
    for task in tasks:
        if task.cache_key in fresh:
            result.skipped += 1
            continue
        if provider.sent >= max_queries:
            result.stop_reason = f"达到 --max-queries 上限（{max_queries} 次）"
            break
        origin, destination, _ = route_points(task.origin, task.destination)
        leg_check = task_check(sessions, task, cutoff)

        def guard(leg_check=leg_check):
            planner_gate.check_deadline()
            budget.check(provider, planner_gate, persisted)
            leg_check()

        provider.check = guard
        try:
            response = provider.route(
                origin, destination, task.mode, day, QUERY_TIME, public=True,
                before_send=planner_gate.wait, before_retry=planner_gate.wait,
            )
        except _SkipTask:
            result.skipped += 1
            continue
        except _StopRun as stop:
            result.paused_reason = str(stop)
            break
        if task.mode == "taxi":
            result.taxi += 1
        else:
            result.walk += 1
        if response.status in ("ok", "empty"):
            persisted += 1
        if response.status == "ok":
            result.ok += 1
            consecutive_non_ok = 0
        else:
            result.failed += 1
            consecutive_non_ok += 1
        if (response.status == "rate_limited" and response.error is not None
                and response.error.code in DAILY_QUOTA_CODES):
            result.stop_reason = f"高德日配额类限流 {response.error.code}"
            break
        if consecutive_non_ok >= MAX_CONSECUTIVE_NON_OK:
            result.stop_reason = f"连续 {MAX_CONSECUTIVE_NON_OK} 次查询结果非 ok"
            break
    result.sent = provider.sent
    if result.stop_reason is None and result.sent and not result.ok:
        result.stop_reason = f"实际发出 {result.sent} 次请求，没有一次成功"
    result.waited = planner_gate.waited
    result.elapsed = monotonic() - started
    return result


def main(argv=None, *, sessions=None, settings=None, client=None, clock=utc_now,
         sleep=default_sleep) -> int:
    parser = argparse.ArgumentParser(description="补查资料地点和火车站之间的共用高德路程快照")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh-within-days", type=int, default=DEFAULT_REFRESH_WITHIN_DAYS)
    parser.add_argument("--max-queries", type=int, default=DEFAULT_MAX_QUERIES)
    parser.add_argument("--daily-budget", type=int, default=DEFAULT_DAILY_BUDGET,
                        help="当天高德总查询次数（含游客规划）到这个数就停")
    parser.add_argument("--stop-at", type=time.fromisoformat, default=DEFAULT_STOP_AT,
                        help="当地时间到这个点就停，默认 17:00，避开晚高峰")
    args = parser.parse_args(argv)
    if args.refresh_within_days < 0:
        parser.error("--refresh-within-days 不能小于 0")
    if args.max_queries < 0:
        parser.error("--max-queries 不能小于 0")
    if args.daily_budget < 0:
        parser.error("--daily-budget 不能小于 0")

    configured = settings if settings is not None else Settings()
    if not configured.amap_web_service_key.get_secret_value().strip():
        print("错误：未配置 AMAP_WEB_SERVICE_KEY", file=sys.stderr)
        return 1
    sessions = sessions if sessions is not None else SessionLocal

    if client is None:
        with httpx.Client(timeout=configured.provider_timeout_seconds) as owned:
            result = run_prefill(
                sessions, configured, owned, clock=clock, dry_run=args.dry_run,
                refresh_within_days=args.refresh_within_days, max_queries=args.max_queries,
                daily_budget=args.daily_budget, stop_at=args.stop_at, sleep=sleep,
            )
    else:
        result = run_prefill(
            sessions, configured, client, clock=clock, dry_run=args.dry_run,
            refresh_within_days=args.refresh_within_days, max_queries=args.max_queries,
            daily_budget=args.daily_budget, stop_at=args.stop_at, sleep=sleep,
        )

    if args.dry_run:
        print(f"dry-run：地点数={result.places} 有向对数={result.pairs} "
              f"待查taxi={result.taxi} 待查walk={result.walk} 已有可跳过={result.skipped}")
        return 0
    if result.stop_reason:
        print(f"停止：{result.stop_reason}", file=sys.stderr)
    elif result.paused_reason:
        print(f"暂停：{result.paused_reason}")
    print(f"地点数={result.places} 有向对数={result.pairs} "
          f"新查taxi={result.taxi} 新查walk={result.walk} "
          f"跳过={result.skipped} 失败={result.failed} 实际请求={result.sent} "
          f"让路等待={result.waited}秒 用时={result.elapsed:.2f}s")
    return 1 if result.stop_reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
