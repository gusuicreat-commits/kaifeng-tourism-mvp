from copy import deepcopy
from datetime import UTC, datetime

from sqlalchemy import inspect
from sqlalchemy.orm import object_session

from bianliang.jobs.errors import InvalidTransition
from bianliang.jobs.models import JobEvent, PlanningJob

RUNNING = frozenset({"preparing", "solving", "reviewing"})
ACTIVE = RUNNING | {"queued"}
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "invalidated"})
BUSINESS_RESULTS = frozenset({"need_user_info", "need_facts", "proven_conflict", "not_found_yet", "feasible"})
NEXT_STAGE = {"queued": "preparing", "preparing": "solving", "solving": "reviewing", "reviewing": "succeeded"}


def transition(job: PlanningJob, to: str, **detail) -> JobEvent:
    previous = job.status
    legal = (previous is None and to == "queued") or (
        previous in ACTIVE and (to == NEXT_STAGE[previous] or to in {"failed", "cancelled", "invalidated"})
    ) or (
        previous in RUNNING and to == "queued" and detail.get("reason") in {"lease_expired", "retryable_error"}
    )
    if not legal:
        raise InvalidTransition(f"Invalid job transition: {previous} -> {to}")
    business_result = detail.get("business_result", job.business_result)
    if business_result is not None and (to != "succeeded" or business_result not in BUSINESS_RESULTS):
        raise InvalidTransition("Business results require a succeeded job and a known result type")
    if to != "succeeded" and (detail.get("result_ref") is not None or job.result_ref is not None):
        raise InvalidTransition("Only succeeded jobs may publish result references")
    session = object_session(job)
    if session is None:
        raise InvalidTransition("Job transitions require a session")
    job.status = to
    if to != "preparing":
        job.progress = None
    job.business_result = business_result
    if "result_ref" in detail:
        job.result_ref = deepcopy(detail["result_ref"])
    if "error" in detail:
        job.error = deepcopy(detail["error"])
    job.updated_at = datetime.now(UTC)
    if to in TERMINAL:
        job.finished_at = job.updated_at
    if to in TERMINAL or to == "queued":
        job.lease_owner = job.lease_expires_at = None
    if inspect(job).pending:
        session.flush([job])
    event = JobEvent(job_id=job.job_id, from_status=previous, to_status=to, detail=deepcopy(detail))
    session.add(event)
    return event
