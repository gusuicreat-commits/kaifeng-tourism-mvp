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
