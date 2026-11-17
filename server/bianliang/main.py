from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from bianliang.content.api import router
from bianliang.content.schemas import HealthView
from bianliang.db import get_session

app = FastAPI(title="Bianliang API", version="2.0")
app.include_router(router)


@app.get("/api/v2/health", response_model=HealthView)
def health(session: Annotated[Session, Depends(get_session)]) -> dict[str, str]:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        session.rollback()
        return {"status": "ok", "database": "unavailable"}
    return {"status": "ok", "database": "ok"}
