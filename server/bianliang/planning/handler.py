import logging
from contextlib import contextmanager
from datetime import time
from time import monotonic

from bianliang.assistant.client import OpenAICompatibleClient
from bianliang.config import Settings
from bianliang.jobs.errors import JobInterrupted, UnsupportedCapability
from bianliang.jobs.handlers import HandlerRegistry, registry
from bianliang.planner.solver import solve
from bianliang.planning.service import plan
from bianliang.planning.prepare import value
from bianliang.planning.transfers import UnavailableTransferProvider
from bianliang.providers.amap import AmapProvider, AmapTransferProvider, station_points
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.requirements.defaults import effective_value, window_for_day


logger = logging.getLogger(__name__)


class PlanningTiming:
    def __init__(self):
        self.started = monotonic()
        self.prepare_seconds = 0.0
        self.route_seconds = 0.0
        self.solve_seconds = 0.0
        self.segments = 0
        self._routes_started = None
        self._amap = None
        self._initial_counts = (0, 0, 0)

    def observe_amap(self, amap):
        self._amap = amap
        self._initial_counts = amap.route_counts()

    def route_progress(self, day_index, day_count, done, total, *, report=None):
        if done == 0:
            self.segments += total
            self._routes_started = monotonic()
        if report is not None:
            report(day_index, day_count, done, total)
        if done == total:
            self.route_seconds += monotonic() - self._routes_started

    def prepared(self):
        # A provisional hotel solve and all daily route lookups occur inside preparation.
        self.prepare_seconds = monotonic() - self.started - self.route_seconds - self.solve_seconds

    @contextmanager
    def solving(self):
        started = monotonic()
        try:
            yield
        finally:
            self.solve_seconds += monotonic() - started

    def log(self, job):
        counts = self._amap.route_counts() if self._amap else self._initial_counts
        requests, trip_hits, public_hits = (end - start for start, end in zip(self._initial_counts, counts))
        logger.info("planning_timing job_id=%s kind=%s total_s=%.1f prepare_s=%.1f segments=%d "
                    "network_queries=%d trip_cache_hits=%d public_cache_hits=%d route_s=%.1f solve_s=%.1f",
                    job.job_id, job.kind, monotonic() - self.started, self.prepare_seconds, self.segments,
                    requests, trip_hits, public_hits, self.route_seconds, self.solve_seconds)


def trip_station_points(snapshot):
    """Station points whose legs this job shares (station_points), checked against everything that can become a day's
    start or end: the conditions, each night's lodging and, for a replan, the base itinerary, its conditions and the
    current position. Hotels a job finds itself are public listings, not the visitor's own places."""
    replan = snapshot.context.get("replan") or {}
    return station_points(snapshot.requirement_document, snapshot.lodging_snapshot,
                          *(replan.get(key) for key in ("base", "base_document", "scope")))


def make_handler(*, provider=None, engine=solve, weather=None, hotels=None, model_client=None):
    def initial(ctx):
        if ctx.job.kind not in ("initial", "resume_after_facts", "alternative", "replan", "trial"):
            raise UnsupportedCapability(ctx.job.kind)
        ctx.timing = PlanningTiming()
        if ctx.job.kind == "trial":
            from bianliang.workflow.trials import run_trial

            return run_trial(ctx, engine)
        if provider is not None:
            if isinstance(provider, AmapTransferProvider) and isinstance(provider.amap, AmapProvider):
                ctx.timing.observe_amap(provider.amap)
            return plan(ctx, provider, engine, weather, hotels=hotels, model_client=model_client)
        settings = Settings()
        document = ctx.input_snapshot.requirement_document
        windows = effective_value(document, "day_windows")
        day = value(document, "dates")["start_date"]
        start = window_for_day(windows, day)["start"]
        def before_query():
            if ctx.should_stop():
                raise JobInterrupted()
            ctx.heartbeat()
        with ProviderService(SnapshotStore(ctx.sessions, trip_id=ctx.job.trip_id), settings=settings) as service:
            ctx.timing.observe_amap(service.amap)
            transfers = AmapTransferProvider(service.amap, departure_time=time.fromisoformat(start), before_query=before_query,
                                             departure_by_date={day: time.fromisoformat(window["start"])
                                                                for day, window in windows.get("overrides", {}).items()},
                                             public_points=trip_station_points(ctx.input_snapshot))
            return plan(ctx, transfers if settings.amap_web_service_key.get_secret_value() else UnavailableTransferProvider(),
                        engine, weather or service.qweather, hotels=hotels or service.flyai,
                        model_client=model_client or OpenAICompatibleClient())

    return initial


def register_initial(handlers: HandlerRegistry = registry):
    if handlers.for_kind("initial") is None:
        handlers.register("plan", make_handler())
