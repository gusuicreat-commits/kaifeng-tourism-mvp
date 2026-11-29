from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from bianliang.content.api import router as content_router
from bianliang.arrange.api import router as arrange_router
from bianliang.accounts.api import router as account_router
from bianliang.accounts.config import AccountSettings
from bianliang.accounts.mail import create_mailer
from bianliang.accounts.quota import DailyLimitExceeded
from bianliang.content.maintenance.api import router as maintenance_router, maintenance_error_handler
from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.schemas import HealthView
from bianliang.db import get_session
from bianliang.workflow.api import router as assistant_router
from bianliang.assistant.speech import router as speech_router
from bianliang.expenses.api import router as expenses_router
from bianliang.jobs.api import router as jobs_router, job_error_handler
from bianliang.jobs.errors import JobError
from bianliang.itinerary.api import router as itinerary_router, itinerary_error_handler
from bianliang.itinerary.errors import ItineraryError
from bianliang.maps.api import router as maps_router
from bianliang.planning.api import router as planning_router
from bianliang.providers.api import router as providers_router
from bianliang.providers.api import trip_router as trip_providers_router
from bianliang.requirements.api import router as requirements_router, requirement_error_handler
from bianliang.requirements.errors import RequirementError
from bianliang.workspace.api import router as workspace_router, workspace_error_handler
from bianliang.workspace.lodging_api import router as lodging_router
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.trip_list import router as trip_list_router

def health(session: Annotated[Session, Depends(get_session)]) -> dict[str, str]:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        session.rollback()
        return {"status": "ok", "database": "unavailable"}
    return {"status": "ok", "database": "ok"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    create_mailer(AccountSettings())
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Bianliang API", version="2.0", lifespan=lifespan)
    for router in (content_router, workspace_router, arrange_router, requirements_router, expenses_router, jobs_router,
                   planning_router, providers_router, trip_providers_router, itinerary_router, maintenance_router,
                   assistant_router, speech_router, lodging_router, maps_router, account_router, trip_list_router):
        app.include_router(router)

    @app.exception_handler(DailyLimitExceeded)
    async def daily_limit_error(request, error):
        return JSONResponse(error.body, status_code=429)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        if request.url.path.startswith("/api/v2/auth/"):
            return JSONResponse({"detail": "invalid_account_request"}, status_code=422)
        return await request_validation_exception_handler(request, error)

    app.add_exception_handler(WorkspaceError, workspace_error_handler)
    app.add_exception_handler(RequirementError, requirement_error_handler)
    app.add_exception_handler(JobError, job_error_handler)
    app.add_exception_handler(ItineraryError, itinerary_error_handler)
    app.add_exception_handler(MaintenanceError, maintenance_error_handler)
    app.get("/api/v2/health", response_model=HealthView)(health)
    return app


app = create_app()
