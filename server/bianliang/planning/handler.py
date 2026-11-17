from bianliang.jobs.errors import UnsupportedCapability
from bianliang.jobs.handlers import HandlerRegistry, registry
from bianliang.planner.solver import solve
from bianliang.planning.service import plan
from bianliang.planning.transfers import UnavailableTransferProvider


def make_handler(*, provider=None, engine=solve):
    provider = provider if provider is not None else UnavailableTransferProvider()

    def initial(ctx):
        if ctx.job.kind != "initial":
            raise UnsupportedCapability(ctx.job.kind)
        return plan(ctx, provider, engine)

    return initial


def register_initial(handlers: HandlerRegistry = registry):
    if handlers.for_kind("initial") is None:
        handlers.register("plan", make_handler())
