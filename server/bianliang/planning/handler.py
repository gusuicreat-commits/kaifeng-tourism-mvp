from datetime import time

from bianliang.assistant.client import OpenAICompatibleClient
from bianliang.config import Settings
from bianliang.jobs.errors import JobInterrupted, UnsupportedCapability
from bianliang.jobs.handlers import HandlerRegistry, registry
from bianliang.planner.solver import solve
from bianliang.planning.service import plan
from bianliang.planning.prepare import value
from bianliang.planning.transfers import UnavailableTransferProvider
from bianliang.providers.amap import AmapTransferProvider
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.requirements.defaults import effective_value, window_for_day


def make_handler(*, provider=None, engine=solve, weather=None, hotels=None, model_client=None):
    def initial(ctx):
        if ctx.job.kind not in ("initial", "resume_after_facts", "alternative", "replan", "trial"):
            raise UnsupportedCapability(ctx.job.kind)
        if ctx.job.kind == "trial":
            from bianliang.workflow.trials import run_trial

            return run_trial(ctx, engine)
        if provider is not None:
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
            transfers = AmapTransferProvider(service.amap, departure_time=time.fromisoformat(start), before_query=before_query,
                                             departure_by_date={day: time.fromisoformat(window["start"])
                                                                for day, window in windows.get("overrides", {}).items()})
            return plan(ctx, transfers if settings.amap_web_service_key.get_secret_value() else UnavailableTransferProvider(),
                        engine, weather or service.qweather, hotels=hotels or service.flyai,
                        model_client=model_client or OpenAICompatibleClient())

    return initial


def register_initial(handlers: HandlerRegistry = registry):
    if handlers.for_kind("initial") is None:
        handlers.register("plan", make_handler())
