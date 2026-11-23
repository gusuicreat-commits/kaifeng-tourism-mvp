from datetime import UTC, datetime
from time import monotonic

from bianliang.jobs.schemas import RouteProgress


class RouteProgressReporter:
    def __init__(self, heartbeat):
        self.heartbeat = heartbeat
        self.started_at = None
        self.last_done = 0
        self.last_write = 0.0

    def __call__(self, day_index: int, day_count: int, done: int, total: int) -> None:
        now = monotonic()
        if done == 0:
            self.started_at = datetime.now(UTC)
        elif done - self.last_done < 10 and now - self.last_write <= 5:
            return
        progress = RouteProgress(day_index=day_index, day_count=day_count, done=done, total=total, started_at=self.started_at)
        self.heartbeat(progress=progress.model_dump(mode="json"))
        self.last_done = done
        self.last_write = now
