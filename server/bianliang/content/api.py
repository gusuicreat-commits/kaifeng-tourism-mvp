from datetime import date as Date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from bianliang.content import repo, schemas
from bianliang.db import get_session

router = APIRouter(prefix="/api/v2/catalog", tags=["catalog"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.get("", response_model=schemas.CatalogPage)
def catalog(
    session: DatabaseSession,
    type: schemas.ItemType | Literal[""] | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    has_vendor: bool | None = None,
    include_vendors: bool = True,
    include_programs: bool = True,
) -> dict:
    return repo.list_catalog(session, type, q, limit, offset, has_vendor=has_vendor,
                             include_vendors=include_vendors, include_programs=include_programs)


@router.get("/{item_id}", response_model=schemas.CatalogDetail)
def catalog_detail(session: DatabaseSession, item_id: str, date: Date | None = None,
                   include_program_sessions: bool = False) -> dict:
    business_date = date or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    detail = repo.get_catalog_item(session, item_id, business_date, include_program_sessions=include_program_sessions)
    if detail is None:
        raise HTTPException(status_code=404, detail="catalog_item_not_found")
    return detail


@router.get("/{item_id}/stages", response_model=schemas.CatalogStages)
def catalog_stages(session: DatabaseSession, item_id: str) -> dict:
    stages = repo.get_catalog_stages(session, item_id)
    if stages is None:
        raise HTTPException(status_code=404, detail="catalog_item_not_found")
    return stages
