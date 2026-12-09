import argparse
import logging
import signal
import socket
from dataclasses import dataclass
from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from bianliang.db import SessionLocal
from bianliang.jobs.errors import (InvalidPlannerInput, JobInterrupted, LeaseLost, RetryableJobError, UnsupportedCapability,
                                   WorkerStopping, error_trace)
from bianliang.jobs.handlers import HandlerOutcome, HandlerRegistry, registry
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.service import is_current_input
from bianliang.jobs.state import RUNNING, transition
from bianliang.workspace.models import Trip

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    trip_id: UUID
    worker_id: str
    attempt: int


def _now(session: Session) -> datetime:
    return session.scalar(select(func.clock_timestamp()))


def _failure(code: str, retryable: bool = False) -> dict:
    return {"code": code, "message": "任务执行未完成，请重试或稍后查看。", "retryable": retryable}


def _lock_job(session: Session, job_id: UUID) -> PlanningJob | None:
    return session.scalar(select(PlanningJob).where(PlanningJob.job_id == job_id).with_for_update())


def _owns(job: PlanningJob | None, claim: Claim, now: datetime) -> bool:
    # The attempt fences late results even when a process reuses a worker ID.
    return (
        job is not None and job.status in RUNNING and job.lease_owner == claim.worker_id and job.attempt == claim.attempt
        and job.lease_expires_at is not None and job.lease_expires_at > now
    )


def _renew(job: PlanningJob, now: datetime, lease_seconds: float) -> None:
    job.heartbeat_at = now
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)


def _stop_status(job: PlanningJob, snapshot: PlanningInputSnapshot | None = None, trip: Trip | None = None) -> str | None:
    if job.invalidated_reason is not None:
        return "invalidated"
    if job.cancel_requested_at is not None:
        return "cancelled"
    if snapshot is not None and not is_current_input(snapshot, trip):
        job.invalidated_reason = "inputs_changed"
        return "invalidated"
    return None


class JobContext:
    def __init__(self, worker: "Worker", claim: Claim):
        self._worker, self._claim = worker, claim
        self._save_result = None
        self.timing = None
        with worker.sessions() as session:
            self.job = session.get(PlanningJob, claim.job_id)
            if self.job is None:
                raise LeaseLost()
            self.input_snapshot = session.get(PlanningInputSnapshot, self.job.input_snapshot_id)
            if self.input_snapshot is None:
                raise LeaseLost()
            session.expunge_all()

    @property
    def sessions(self):
        return self._worker.sessions

    @property
    def heartbeat_interval(self):
        return min(5.0, self._worker.lease_seconds / 3)

    def checkpoint(self, write: Callable):
        if self._worker.stopping.is_set():
            raise WorkerStopping()
        with self._worker.sessions.begin() as session:
            if session.scalar(select(Trip.trip_id).where(Trip.trip_id == self._claim.trip_id).with_for_update()) is None:
                raise LeaseLost()
            job = _lock_job(session, self._claim.job_id)
            now = _now(session)
            if not _owns(job, self._claim, now):
                raise LeaseLost()
            _renew(job, now, self._worker.lease_seconds)
            return write(session)

    def save_on_success(self, write: Callable[[Session], None]):
        if self._save_result is not None:
            raise ValueError("Result writer already registered")
        self._save_result = write

    def _progress(self, stage: str | None = None, *, progress: dict | None = None) -> None:
        if self._worker.stopping.is_set():
            raise WorkerStopping()
        with self._worker.sessions.begin() as session:
            job = _lock_job(session, self._claim.job_id)
            now = _now(session)
            if not _owns(job, self._claim, now):
                raise LeaseLost()
            if stage is not None and job.status != stage:
                transition(job, stage, reason="stage_advanced")
            if progress is not None:
                if _stop_status(job) is not None:
                    raise JobInterrupted()
                job.progress = progress
            _renew(job, now, self._worker.lease_seconds)
            session.flush()
            session.expunge(job)
            self.job = job

    def advance(self, stage: str) -> None:
        if stage not in RUNNING:
            raise ValueError("Unknown execution stage")
        self._progress(stage)

    def heartbeat(self, *, progress: dict | None = None) -> None:
        self._progress(progress=progress)

    def should_stop(self) -> bool:
        if self._worker.stopping.is_set():
            return True
        with self._worker.sessions() as session:
            job = session.get(PlanningJob, self._claim.job_id)
            return not _owns(job, self._claim, _now(session)) or job.cancel_requested_at is not None or job.invalidated_reason is not None


class Worker:
    def __init__(
        self, sessions: sessionmaker = SessionLocal, *, worker_id: str | None = None,
        lease_seconds: float = 60, poll_seconds: float = 1, handlers: HandlerRegistry | None = None,
    ):
        if lease_seconds <= 0 or poll_seconds <= 0:
            raise ValueError("Worker intervals must be positive")
        if handlers is None:
            from bianliang.planning.handler import register_initial

            register_initial(registry)
            handlers = registry
        self.sessions, self.handlers = sessions, handlers
        self.worker_id = worker_id or f"{socket.gethostname()}-{uuid4().hex}"
        self.lease_seconds, self.poll_seconds = lease_seconds, poll_seconds
        self.stopping = Event()

    def claim(self, *, job_id: UUID | None = None) -> Claim | None:
        if self.stopping.is_set():
            return None
        with self.sessions.begin() as session:
            statement = select(PlanningJob).where(or_(
                and_(PlanningJob.status == "queued", PlanningJob.not_before <= func.clock_timestamp()),
                and_(PlanningJob.status.in_(RUNNING), PlanningJob.lease_expires_at < func.clock_timestamp()),
            ))
            if job_id is not None:
                statement = statement.where(PlanningJob.job_id == job_id)
            job = session.scalar(statement.order_by(PlanningJob.kind == "trial", PlanningJob.created_at, PlanningJob.job_id)
                                 .with_for_update(skip_locked=True).limit(1))
            if job is None or self.stopping.is_set():
                return None
            if job.status in RUNNING:
                transition(job, "queued", reason="lease_expired", previous_owner=job.lease_owner, attempt=job.attempt)
            job.attempt += 1
            if job.attempt > job.max_attempts:
                transition(job, "failed", error=_failure("lease_expired_max_attempts"))
                return None
            stop_status = _stop_status(job)
            if stop_status is not None:
                transition(job, stop_status, reason=job.invalidated_reason or "user_cancelled")
                return None
            now = _now(session)
            transition(job, "preparing", reason="claimed", worker_id=self.worker_id, attempt=job.attempt)
            job.error = None
            job.lease_owner = self.worker_id
            job.started_at = job.started_at or now
            _renew(job, now, self.lease_seconds)
            return Claim(job.job_id, job.trip_id, self.worker_id, job.attempt)

    def _finish(self, claim: Claim, *, outcome: HandlerOutcome | None = None, failure: dict | None = None,
                save_result: Callable[[Session], None] | None = None) -> bool:
        if self.stopping.is_set():
            return False
        with self.sessions.begin() as session:
            trip = session.scalar(select(Trip).where(Trip.trip_id == claim.trip_id).with_for_update())
            if trip is None:
                return False
            job = _lock_job(session, claim.job_id)
            now = _now(session)
            if not _owns(job, claim, now):
                return False
            snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
            stop_status = _stop_status(job, snapshot, trip)
            if stop_status is not None:
                detail = {"reason": job.invalidated_reason or "user_cancelled"}
                if outcome is not None:
                    detail["discarded_result"] = outcome.model_dump(mode="json")
                if failure is not None:
                    detail["discarded_error"] = failure
                transition(job, stop_status, **detail)
            elif failure is not None:
                if failure["retryable"] and job.attempt < job.max_attempts:
                    job.not_before = now + timedelta(seconds=2 ** job.attempt)
                    transition(job, "queued", reason="retryable_error", error=failure,
                               not_before=job.not_before.isoformat())
                else:
                    transition(job, "failed", error=failure)
            else:
                # The lease and input checks protect business rows and the job result in one transaction.
                if save_result is not None:
                    save_result(session)
                transition(job, "succeeded", **outcome.model_dump(mode="json"), error=None)
                return True
        return False

    def execute(self, claim: Claim) -> None:
        try:
            ctx = JobContext(self, claim)
            handler = self.handlers.for_kind(ctx.job.kind)
            if handler is None:
                self._finish(claim, failure=_failure("handler_not_registered"))
                return
            if ctx.should_stop():
                self._finish(claim)
                return
            outcome = HandlerOutcome.model_validate(handler(ctx))
            succeeded = self._finish(claim, outcome=outcome, save_result=ctx._save_result)
            if succeeded and ctx.timing is not None:
                ctx.timing.log(ctx.job)
        except (LeaseLost, WorkerStopping):
            return
        except JobInterrupted:
            self._finish(claim)
        except RetryableJobError:
            self._finish(claim, failure=_failure("retryable_handler_error", retryable=True))
        except UnsupportedCapability as error:
            self._finish(claim, failure={**_failure("capability_not_supported"), "detail": error.detail})
        except InvalidPlannerInput as error:
            logger.error("Planning job %s was rejected by the planner input checks (%s)\n%s", claim.job_id, error, error_trace(error))
            self._finish(claim, failure=_failure("planner_invalid_input"))
        except Exception as error:
            logger.error("Planning job %s failed\n%s", claim.job_id, error_trace(error))
            self._finish(claim, failure=_failure("handler_failed"))

    def run_once(self, *, job_id: UUID | None = None) -> bool:
        claim = self.claim(job_id=job_id)
        if claim is None:
            return False
        self.execute(claim)
        return True

    def request_stop(self, signum=None, frame=None) -> None:
        self.stopping.set()

    def run(self, *, once: bool = False) -> None:
        while not self.stopping.is_set():
            try:
                worked = self.run_once()
            except SQLAlchemyError:
                logger.error("Job database operation failed; waiting for the next poll")
                worked = False
            if once:
                return
            if not worked:
                self.stopping.wait(self.poll_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the persistent planning worker")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--lease-seconds", type=float, default=60)
    parser.add_argument("--poll-seconds", type=float, default=1)
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    if args.lease_seconds <= 0 or args.poll_seconds <= 0:
        parser.error("Worker intervals must be positive")
    # Warnings only: request logs at INFO would print provider URLs that carry API keys. The planning timing line is
    # the one INFO record kept; it carries only numbers and the job ID.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("bianliang.planning.handler").setLevel(logging.INFO)
    worker = Worker(worker_id=args.worker_id, lease_seconds=args.lease_seconds, poll_seconds=args.poll_seconds)
    signal.signal(signal.SIGTERM, worker.request_stop)
    signal.signal(signal.SIGINT, worker.request_stop)
    worker.run(once=args.once)


if __name__ == "__main__":
    main()
