from typing import Any


class RequirementError(Exception):
    def __init__(self, status_code: int, detail: str, **data: Any):
        super().__init__(detail)
        self.status_code = status_code
        self.body = {"detail": detail, **data}


class InvalidChange(Exception):
    def __init__(self, reason: str):
        self.reason = reason
