from typing import Annotated, Literal
from uuid import UUID
import secrets

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StrictStr
from sqlalchemy import select

from bianliang.config import Settings
from bianliang.content.duplicates import possible_duplicates
from bianliang.content.maintenance import gaps, service
from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, object_type_for_file, parse_file
from bianliang.content.maintenance.models import ContentChangeSet
from bianliang.workspace.api import DatabaseSession, transaction
from bianliang.workspace.schemas import RequestBody


def require_maintainer(token: Annotated[str | None, Header(alias="X-BL-Maintainer")] = None):
    expected = Settings().maintainer_token.get_secret_value()
    if not expected:
        raise MaintenanceError(503, "maintenance_disabled")
    if token is None or not secrets.compare_digest(token.encode(), expected.encode()):
        raise MaintenanceError(401, "maintainer_required")


router = APIRouter(prefix="/api/v2/admin/catalog", tags=["catalog-maintenance"], dependencies=[Depends(require_maintainer)])


def maintenance_error_handler(request: Request, error: MaintenanceError):
    return JSONResponse(status_code=error.status_code, content=error.body)


class MergeRequest(RequestBody):
    keep: StrictStr
    retire: list[StrictStr] = Field(min_length=1)
    note: Annotated[str, Field(strict=True, min_length=1)]


@router.post("/imports", status_code=201)
async def import_files(request: Request, session: DatabaseSession, object_type: str | None = None,
                       title: str = "Catalog import", source_note: str = ""):
    content_type = request.headers.get("content-type", "")
    records = []
    if content_type.startswith("multipart/form-data"):
        async with request.form() as form:
            object_type = object_type or form.get("object_type")
            title, source_note = form.get("title", title), form.get("source_note", source_note)
            for _, file in form.multi_items():
                if not hasattr(file, "filename"):
                    continue
                kind = object_type or object_type_for_file(file.filename)
                records.extend(parse_file(await file.read(), kind, csv_format=file.filename.lower().endswith(".csv")))
    else:
        records = parse_file(await request.body(), object_type, csv_format="csv" in content_type)
    if not records:
        raise MaintenanceError(422, "import_records_required")
    with transaction(session):
        change_set = create_change_set(session, records, title=title, source_note=source_note)
        return service.set_view(session, change_set)


@router.get("/change-sets")
def list_change_sets(session: DatabaseSession, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                     offset: Annotated[int, Query(ge=0)] = 0):
    rows = session.scalars(select(ContentChangeSet).order_by(ContentChangeSet.created_at.desc(), ContentChangeSet.change_set_id)
                           .limit(limit).offset(offset))
    return {"items": [service.set_view(session, row, detail=False) for row in rows]}


@router.get("/change-sets/{change_set_id}")
def get_change_set(change_set_id: UUID, session: DatabaseSession):
    return service.set_view(session, service.get_change_set(session, change_set_id))


@router.post("/change-sets/{change_set_id}/validate")
def validate_change_set(change_set_id: UUID, session: DatabaseSession):
    with transaction(session):
        return service.set_view(session, service.validate_change_set(session, change_set_id))


@router.post("/revisions/{change_set_id}/publish")
def publish_change_set(change_set_id: UUID, session: DatabaseSession):
    with transaction(session):
        change_set, published_objects = service.publish(session, change_set_id)
        result = service.set_view(session, change_set)
    # A failed recheck cannot roll back a committed public revision; it can be retried independently.
    from bianliang.planning.gap_recheck import recheck_gaps

    with transaction(session):
        result["gap_recheck"] = recheck_gaps(session, published_objects, change_set_id=change_set_id)
    return result


@router.get("/possible-duplicates")
def get_possible_duplicates(session: DatabaseSession):
    return {"items": possible_duplicates(session)}


@router.get("/fact-gaps")
def get_fact_gaps(session: DatabaseSession, status: Literal["open", "resolved", "not_applicable"] = "open"):
    return {"items": gaps.list_fact_gaps(session, status)}


@router.post("/merge", status_code=201)
def merge(body: MergeRequest, session: DatabaseSession):
    with transaction(session):
        return service.set_view(session, service.merge(session, body.keep, body.retire, body.note))
