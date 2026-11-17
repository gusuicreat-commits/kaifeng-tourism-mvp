from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from bianliang.jobs.schemas import BusinessResult

if TYPE_CHECKING:
    from bianliang.jobs.worker import JobContext


class HandlerOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_result: BusinessResult
    result_ref: dict[str, Any] | None = None


Handler = Callable[["JobContext"], HandlerOutcome]
HANDLER_NAMES = {kind: "plan" for kind in ("initial", "alternative", "replan", "resume_after_facts", "trial")}


class HandlerRegistry:
    def __init__(self):
        self._handlers: dict[str, Handler] = {}

    def register(self, name: str, handler: Handler) -> None:
        if name in self._handlers:
            raise ValueError("Handler already registered")
        self._handlers[name] = handler

    def for_kind(self, kind: str) -> Handler | None:
        return self._handlers.get(HANDLER_NAMES.get(kind, kind))


registry = HandlerRegistry()
