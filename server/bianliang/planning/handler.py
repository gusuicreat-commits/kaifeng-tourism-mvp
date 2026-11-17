from bianliang.jobs.errors import JobInterrupted, UnsupportedCapability
from bianliang.jobs.handlers import HandlerRegistry, registry
from bianliang.planner.solver import solve
from bianliang.planning.service import plan
from bianliang.planning.prepare import value
from bianliang.planning.transfers import UnavailableTransferProvider
from bianliang.providers.amap import AmapTransferProvider
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore


def make_handler(*, provider=None, engine=solve):
    def initial(ctx):
        if ctx.job.kind not in ("initial", "resume_after_facts"):
            raise UnsupportedCapability(ctx.job.kind)
        if provider is not None:
            return plan(ctx, provider, engine)
        settings = Settings()
        if not settings.amap_web_service_key.get_secret_value():
            return plan(ctx, UnavailableTransferProvider(), engine)
        document = ctx.input_snapshot.requirement_document
        windows = value(document, "day_windows")
        day = value(document, "dates")["start_date"]
        start = windows.get("overrides", {}).get(day, windows["default"])["start"]
        def before_query():
            if ctx.should_stop():
                raise JobInterrupted()
            ctx.heartbeat()
        with ProviderService(SnapshotStore(ctx.sessions), settings=settings) as service:
            return plan(ctx, AmapTransferProvider(service.amap, departure_time=time.fromisoformat(start), before_query=before_query), engine)

    return initial


def register_initial(handlers: HandlerRegistry = registry):
    if handlers.for_kind("initial") is None:
        handlers.register("plan", make_handler())
from datetime import time

from bianliang.config import Settings
