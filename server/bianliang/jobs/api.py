from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from bianliang.jobs import schemas, service
from bianliang.jobs.errors import JobError
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction

router = APIRouter(prefix="/api/v2", tags=["planning-jobs"])


def job_error_handler(request: Request, error: JobError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.body)


@router.post("/trips/{trip_id}/planning-jobs", status_code=201, response_model=schemas.JobResponse)
def create_job(trip_id: UUID, body: schemas.CreateJob, owner_ref: OwnerRef, session: DatabaseSession, response: Response):
    with transaction(session):
        job, created = service.create_job(session, trip_id, owner_ref, body)
        response.status_code = 201 if created else 200
        return schemas.JobResponse(job=service.job_view(session, job))


@router.get("/planning-jobs/{job_id}", response_model=schemas.JobView)
def get_job(job_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    return service.job_view(session, service.get_job(session, job_id, owner_ref))


@router.post("/planning-jobs/{job_id}/cancel", response_model=schemas.JobResponse)
def cancel_job(job_id: UUID, owner_ref: OwnerRef, session: DatabaseSession, response: Response):
    with transaction(session):
        job, response.status_code = service.cancel_job(session, job_id, owner_ref)
        return schemas.JobResponse(job=service.job_view(session, job))


@router.post("/planning-jobs/{job_id}/retry", status_code=201, response_model=schemas.JobResponse)
def retry_job(job_id: UUID, body: schemas.RetryJob, owner_ref: OwnerRef, session: DatabaseSession, response: Response):
    with transaction(session):
        job, created = service.retry_job(session, job_id, owner_ref, body)
        response.status_code = 201 if created else 200
        return schemas.JobResponse(job=service.job_view(session, job))
