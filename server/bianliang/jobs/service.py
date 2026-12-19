from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.jobs import schemas
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import ACTIVE, transition
from bianliang.requirements.service import current_document, dates_value, missing_fields
from bianliang.workspace.models import InterestSnapshot, Trip
from bianliang.workspace.service import get_trip, needs_interest_confirmation


def is_current_input(snapshot: PlanningInputSnapshot, trip: Trip, *, ignore_expenses: bool = False) -> bool:
    return (
        snapshot.interest_snapshot_id == trip.current_interest_snapshot_id
        and snapshot.requirement_revision_no == trip.requirement_revision
        and (ignore_expenses or snapshot.expense_revision == trip.expense_revision)
        and snapshot.lodging_revision == trip.lodging_revision
        and snapshot.coverage_revision == trip.coverage_revision
        and snapshot.base_itinerary_version_id == trip.current_itinerary_version_id
        and snapshot.progress_version == trip.progress_version
        and (not snapshot.replan_scope or snapshot.replan_scope == trip.replan_scope)
    )


def can_preview_adjustment(job: PlanningJob, snapshot: PlanningInputSnapshot, trip: Trip) -> bool:
    return bool(trip.current_itinerary_version_id and job.kind in {"replan", "alternative", "resume_after_facts"}
                and job.scope.get("dates") and job.status == "succeeded" and (job.result_ref or {}).get("candidate_id")
                and is_current_input(snapshot, trip, ignore_expenses=True))


def get_job(session: Session, job_id: UUID, owner_ref: str, *, lock: bool = False) -> PlanningJob:
    statement = select(PlanningJob).join(Trip).where(PlanningJob.job_id == job_id, Trip.owner_ref == owner_ref)
    if lock:
        statement = statement.with_for_update(of=PlanningJob)
    job = session.scalar(statement.execution_options(populate_existing=True))
    if job is None:
        raise JobError(404, "job_not_found")
    return job


def _lock_owned_job(session: Session, job_id: UUID, owner_ref: str) -> tuple[PlanningJob, Trip]:
    job = get_job(session, job_id, owner_ref)
    # Input writers also lock trips before jobs.
    trip = get_trip(session, job.trip_id, owner_ref, lock=True)
    return get_job(session, job_id, owner_ref, lock=True), trip


def invalidate_stale_jobs(session: Session, trip_id: UUID, reason: str) -> None:
    trip = session.scalar(select(Trip).where(Trip.trip_id == trip_id).with_for_update()
                          .execution_options(populate_existing=True))
    rows = session.execute(
        select(PlanningJob, PlanningInputSnapshot)
        .join(PlanningInputSnapshot, PlanningJob.input_snapshot_id == PlanningInputSnapshot.input_snapshot_id)
        .where(PlanningJob.trip_id == trip_id, PlanningJob.status.in_(ACTIVE))
        .order_by(PlanningJob.created_at, PlanningJob.job_id).with_for_update(of=PlanningJob)
        .execution_options(populate_existing=True)
    ).all()
    for job, snapshot in rows:
        if is_current_input(snapshot, trip):
            continue
        job.invalidated_reason = reason
        if job.status == "queued":
            transition(job, "invalidated", reason=reason)
        else:
            job.cancel_requested_at = job.cancel_requested_at or datetime.now(UTC)
    session.flush()


def _check_inputs(session: Session, trip: Trip, document: dict, *, accepted_adjustment=False) -> None:
    reasons = []
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    if snapshot is None or (not accepted_adjustment and (needs_interest_confirmation(trip, snapshot) or not snapshot.participating_groups)):
        reasons.append({"code": "interests_not_confirmed"})
    missing = missing_fields(document)
    if missing:
        reasons.append({"code": "missing_key_requirements", "fields": missing})
    if reasons:
        raise JobError(422, "planning_prerequisites_failed", reasons=reasons)


def _resume_inputs(session, trip, owner_ref, original_job_id):
    from bianliang.planning.gap_recheck import prepare_current

    original = get_job(session, original_job_id, owner_ref)
    latest = session.scalar(select(PlanningJob.job_id).where(
        PlanningJob.trip_id == trip.trip_id, PlanningJob.kind != "trial", PlanningJob.status == "succeeded", PlanningJob.business_result == "need_facts",
    ).order_by(PlanningJob.created_at.desc(), PlanningJob.job_id.desc()).limit(1))
    if original.trip_id != trip.trip_id or latest != original.job_id:
        raise JobError(422, "resume_job_not_latest_need_facts")
    source = session.get(PlanningInputSnapshot, original.input_snapshot_id)
    prepared = prepare_current(session, trip, replan_scope=original.scope if source.replan_scope else None)
    if prepared["business_result"] == "need_user_info":
        blocking = [need for need in prepared["needs"] if need["requirement"] == "blocking"]
        raise JobError(422, "planning_prerequisites_failed", reasons=[{"code": "missing_user_decisions", "needs": blocking}])
    return original, prepared


def create_job(
    session: Session, trip_id: UUID, owner_ref: str, body: schemas.CreateJob, *, retry_of_job_id: UUID | None = None,
    accepted_adjustment: bool = False, today=None, now=None,
) -> tuple[PlanningJob, bool]:
    if body.kind not in ("initial", "resume_after_facts", "replan", "alternative"):
        raise JobError(422, "kind_not_supported_yet")
    trip = get_trip(session, trip_id, owner_ref, lock=True)
    existing = session.scalar(select(PlanningJob).where(
        PlanningJob.trip_id == trip_id, PlanningJob.idempotency_key == body.idempotency_key,
    ))
    if existing is not None:
        if body.kind == "resume_after_facts" and (existing.kind != body.kind or existing.retry_of_job_id != (retry_of_job_id or body.resume_of_job_id)):
            raise JobError(409, "idempotency_key_reused")
        return existing, False
    if body.kind == "initial" and trip.current_itinerary_version_id and trip.lifecycle in ("in_progress", "finished"):
        raise JobError(409, "trip_in_progress_use_replan" if trip.lifecycle == "in_progress" else "trip_finished")
    document = current_document(session, trip)
    replan = body.kind == "replan" or (body.kind == "alternative" and bool(body.scope))
    scope, context = {}, {}
    if replan:
        from bianliang.planning.replan import freeze_context, validate_scope

        if trip.current_itinerary_version_id is None or trip.lifecycle not in ("confirmed", "in_progress"):
            raise JobError(422, "no_itinerary")
        scope = validate_scope(body.scope, document, lifecycle=trip.lifecycle, today=today, now=now)
        if body.stay_extensions:
            scope["stay_extensions"] = [row.model_dump() for row in body.stay_extensions]
        context["replan"] = freeze_context(session, trip, scope, today=today, now=now)
        trip.replan_scope = scope
        session.flush()
    _check_inputs(session, trip, document, accepted_adjustment=accepted_adjustment)
    original, prepared = None, None
    if body.kind == "resume_after_facts":
        original, prepared = _resume_inputs(session, trip, owner_ref, body.resume_of_job_id)
        retry_of_job_id = retry_of_job_id or original.job_id
        original_input = session.get(PlanningInputSnapshot, original.input_snapshot_id)
        if original_input.replan_scope:
            from bianliang.planning.replan import freeze_context, validate_scope

            scope = validate_scope(body.scope or original.scope, document, lifecycle=trip.lifecycle)
            context["replan"] = freeze_context(session, trip, scope)
            trip.replan_scope = scope
            session.flush()
    active = session.execute(
        select(PlanningJob, PlanningInputSnapshot)
        .join(PlanningInputSnapshot, PlanningJob.input_snapshot_id == PlanningInputSnapshot.input_snapshot_id)
        .where(PlanningJob.trip_id == trip_id, PlanningJob.kind != "trial",
               (PlanningJob.status.in_(ACTIVE)) | ((PlanningJob.status == "succeeded") & (PlanningJob.business_result == "proven_conflict")))
        .order_by(PlanningJob.created_at, PlanningJob.job_id)
    ).all()
    for job, snapshot in active:
        if job.status == "succeeded":
            from bianliang.planning.facts import load_facts

            if snapshot.fact_snapshot.get("available_facts") != load_facts(session):
                continue
        if is_current_input(snapshot, trip) and job.kind == body.kind and (body.kind == "initial" or (
                job.scope == (scope or body.scope) and job.objective == body.objective)):
            if original is not None and (job.kind != body.kind or job.retry_of_job_id != retry_of_job_id):
                raise JobError(409, "planning_job_active")
            return job, False
    invalidate_stale_jobs(session, trip_id, "inputs_changed")
    from bianliang.workspace.lodging import choices, commitments, columns
    from bianliang.workspace.coverage import active_exceptions
    from bianliang.planning.facts import json_value

    dates = dates_value(document)
    # 只带新日期范围里还要过夜的住处：缩短行程后留下的旧住处不能当成某天的终点。
    lodging = {"overnights": [{key: json_value(val) for key, val in columns(row).items()}
                              for row in choices(session, trip_id)
                              if dates and dates["start_date"] <= str(row.night_date) < dates["end_date"]],
               "commitments": [{key: json_value(val) for key, val in columns(row).items()}
                               for row in commitments(session, trip_id)]}
    snapshot = PlanningInputSnapshot(
        trip_id=trip_id, interest_snapshot_id=trip.current_interest_snapshot_id,
        requirement_revision_no=trip.requirement_revision, requirement_document=deepcopy(document),
        expense_revision=trip.expense_revision, base_itinerary_version_id=trip.current_itinerary_version_id,
        progress_version=trip.progress_version,
        lodging_revision=trip.lodging_revision, lodging_snapshot=lodging,
        coverage_revision=trip.coverage_revision,
        replan_scope=scope, context={**context, "coverage_exceptions": active_exceptions(session, trip)},
    )
    session.add(snapshot)
    session.flush()
    job = PlanningJob(
        job_id=uuid4(), trip_id=trip_id, input_snapshot_id=snapshot.input_snapshot_id, kind=body.kind,
        scope=deepcopy(scope or body.scope or (original.scope if original else {})),
        objective=body.objective if body.objective is not None else original.objective if original else None,
        idempotency_key=body.idempotency_key,
        retry_of_job_id=retry_of_job_id, created_at=datetime.now(UTC),
    )
    session.add(job)
    transition(job, "queued", reason="created")
    session.flush()
    if original is not None:
        from bianliang.planning.gap_recheck import retire_inapplicable_gaps

        retire_inapplicable_gaps(session, original, prepared, job.job_id)
    return job, True


def cancel_job(session: Session, job_id: UUID, owner_ref: str) -> tuple[PlanningJob, int]:
    job, _ = _lock_owned_job(session, job_id, owner_ref)
    if job.status not in ACTIVE:
        return job, 200
    job.cancel_requested_at = job.cancel_requested_at or datetime.now(UTC)
    if job.status == "queued":
        transition(job, "cancelled", reason="user_cancelled")
        status_code = 200
    else:
        status_code = 202
    session.flush()
    return job, status_code


def retry_job(session: Session, job_id: UUID, owner_ref: str, body: schemas.RetryJob) -> tuple[PlanningJob, bool]:
    original, _ = _lock_owned_job(session, job_id, owner_ref)
    unfinished = original.status == "succeeded" and original.business_result == "not_found_yet"
    if original.status not in {"failed", "cancelled", "invalidated"} and not unfinished:
        raise JobError(409, "job_not_retryable")
    resume = original
    while resume.kind == "resume_after_facts" and resume.business_result != "need_facts" and resume.retry_of_job_id:
        resume = get_job(session, resume.retry_of_job_id, owner_ref)
    return create_job(session, original.trip_id, owner_ref, schemas.CreateJob(
        kind=original.kind, idempotency_key=body.idempotency_key, scope=original.scope, objective=original.objective,
        resume_of_job_id=resume.job_id if original.kind == "resume_after_facts" else None,
    ), retry_of_job_id=original.job_id)


def job_view(session: Session, job: PlanningJob) -> schemas.JobView:
    snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id)
    trip = session.get(Trip, job.trip_id)
    events = list(session.scalars(select(JobEvent).where(JobEvent.job_id == job.job_id)
                                  .order_by(JobEvent.event_id.desc()).limit(20)))
    return schemas.JobView(
        job_id=job.job_id, trip_id=job.trip_id, kind=job.kind, scope=job.scope, status=job.status,
        business_result=job.business_result, result_ref=job.result_ref, error=job.error, progress=job.progress,
        cancel_requested=job.cancel_requested_at is not None, invalidated_reason=job.invalidated_reason,
        retry_of_job_id=job.retry_of_job_id, attempt=job.attempt, input=snapshot,
        is_current_input=is_current_input(snapshot, trip), can_preview_adjustment=can_preview_adjustment(job, snapshot, trip),
        events=list(reversed(events)),
    )


def latest_job_view(session: Session, trip: Trip) -> dict | None:
    row = session.execute(
        select(PlanningJob, PlanningInputSnapshot)
        .join(PlanningInputSnapshot, PlanningJob.input_snapshot_id == PlanningInputSnapshot.input_snapshot_id)
        .where(PlanningJob.trip_id == trip.trip_id, PlanningJob.kind != "trial")
        .order_by(PlanningJob.created_at.desc(), PlanningJob.job_id.desc()).limit(1)
    ).first()
    if row is None:
        return None
    job, snapshot = row
    return {"job_id": job.job_id, "status": job.status, "business_result": job.business_result,
            "is_current_input": is_current_input(snapshot, trip)}
