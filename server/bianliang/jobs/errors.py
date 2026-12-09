import traceback


class JobError(Exception):
    def __init__(self, status_code: int, detail: str, **extra):
        super().__init__(detail)
        self.status_code = status_code
        self.body = {"detail": detail, **extra}


class InvalidTransition(ValueError):
    pass


class RetryableJobError(Exception):
    """A transient handler failure; its private message is never persisted."""


class LeaseLost(Exception):
    pass


class WorkerStopping(Exception):
    pass


class UnsupportedCapability(Exception):
    def __init__(self, detail: str):
        self.detail = detail


class InvalidPlannerInput(Exception):
    pass


class JobInterrupted(Exception):
    pass


def error_trace(error: BaseException) -> str:
    """Exception types and code lines, oldest cause first, without messages: messages and SQL parameters can carry
    a traveller's places or a provider key, which process logs must not keep."""
    parts = []
    while error is not None:
        frames = "".join(traceback.format_list(traceback.extract_tb(error.__traceback__)))
        parts.append(f"{type(error).__module__}.{type(error).__qualname__}\n{frames}")
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "\n".join(reversed(parts))
