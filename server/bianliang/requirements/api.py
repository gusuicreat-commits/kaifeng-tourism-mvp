from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from bianliang.requirements import schemas, service
from bianliang.requirements.errors import RequirementError
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction
from bianliang.workspace.service import get_trip

router = APIRouter(prefix="/api/v2", tags=["requirements"])


def requirement_error_handler(request: Request, error: RequirementError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.body)


@router.get("/trips/{trip_id}/requirements", response_model=schemas.RequirementsView)
def get_requirements(trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession):
    return service.requirements_view(session, get_trip(session, trip_id, owner_ref))


@router.get("/trips/{trip_id}/requirements/revisions/{revision_no}", response_model=schemas.RevisionView)
def get_revision(trip_id: UUID, revision_no: int, owner_ref: OwnerRef, session: DatabaseSession):
    return service.get_revision(session, get_trip(session, trip_id, owner_ref), revision_no)


@router.patch("/trips/{trip_id}/requirements", response_model=schemas.PatchResult)
def patch_requirements(trip_id: UUID, body: schemas.PatchRequirements, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return service.patch_requirements(session, trip_id, owner_ref, body)


@router.get("/trips/{trip_id}/questions")
def get_questions(
    trip_id: UUID, owner_ref: OwnerRef, session: DatabaseSession,
    status: Annotated[Literal["open", "answered", "superseded", "cancelled"] | None, Query()] = "open",
) -> dict[str, list[schemas.QuestionView]]:
    get_trip(session, trip_id, owner_ref)
    return {"questions": [schemas.QuestionView.model_validate(question) for question in service.list_questions(session, trip_id, status)]}


@router.post("/questions/{question_id}/answers", response_model=schemas.AnswerResult)
def answer_question(question_id: UUID, body: schemas.AnswerQuestion, owner_ref: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return service.answer_question(session, question_id, owner_ref, body)
