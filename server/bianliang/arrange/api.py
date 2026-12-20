from datetime import datetime, time
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

from bianliang.accounts.identity import get_existing_owner
from bianliang.arrange.cards import Card, version
from bianliang.arrange.catalog import starter_sets
from bianliang.arrange.inputs import Alternatives, Inputs, Pick, Preview, Submit
from bianliang.arrange.models import ArrangeReceipt
from bianliang.content.opening import SHANGHAI
from bianliang.jobs import service as jobs
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningJob
from bianliang.jobs.schemas import CreateJob
from bianliang.planning.transfers import UnavailableTransferProvider
from bianliang.providers.amap import AmapTransferProvider
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.requirements import pending_periods, service as requirements
from bianliang.requirements.errors import RequirementError
from bianliang.workspace import service as workspace
from bianliang.workspace.api import DatabaseSession, transaction
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.schemas import BasketItemWrite


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def private(request):
            try:
                response = await handle(request)
            except (RequirementError, JobError) as error:
                response = JSONResponse(jsonable_encoder(error.body), status_code=error.status_code)
            except (WorkspaceError, HTTPException) as error:
                response = JSONResponse({"detail": error.detail}, status_code=error.status_code)
            except RequestValidationError as error:
                response = JSONResponse({"detail": jsonable_encoder(error.errors())}, status_code=422)
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return private


router = APIRouter(prefix="/api/v2/trips/{trip_id}/arrange", tags=["arrange"], route_class=PrivateRoute)
Owner = Annotated[str, Depends(get_existing_owner)]


def local_now():
    return datetime.now(SHANGHAI)


def travel_source(trip_id: UUID, session: DatabaseSession):
    with ProviderService(SnapshotStore(session=session, trip_id=trip_id, persist=False, read_cache=True)) as service:
        def routes(start, public_points):
            if not service.amap.key:
                return UnavailableTransferProvider()
            return AmapTransferProvider(service.amap, departure_time=time.fromisoformat(start), public_points=public_points)

        yield routes


class CardFactory:
    def __init__(self, trip_id: UUID, owner: Owner, session: DatabaseSession, starters=Depends(starter_sets),
                 routes=Depends(travel_source), now=Depends(local_now)):
        self.session, self.owner, self.trip_id = session, owner, trip_id
        self.now, self.starters, self.routes = now, starters, routes

    def trip(self, lock=False):
        return workspace.get_trip(self.session, self.trip_id, self.owner, lock=lock)

    def card(self, trip, inputs, now=None):
        return Card(self.session, trip, inputs, now or self.now, self.starters, self.routes)


Factory = Annotated[CardFactory, Depends()]


@router.get("/card")
def read_card(factory: Factory):
    return factory.card(factory.trip(), Inputs()).view


@router.post("/card/preview")
def preview_card(body: Preview, factory: Factory):
    return factory.card(factory.trip(), body.merged()).view


@router.post("/alternatives")
def alternatives(body: Alternatives, factory: Factory):
    inputs = body.merged()
    card = factory.card(factory.trip(), inputs)
    recommender = card.recommenders.get(body.date)
    if not recommender:
        raise RequirementError(422, "not_in_arrange_recommendation")
    offer = next(row["recommendation"] for row in card.view["days"] if row["date"] == str(body.date))
    items = recommender.alternatives(inputs.picks.get(body.date, Pick()), offer, body.item_id)
    return {"item_id": body.item_id, "date": str(body.date), "alternatives": items}


def result(session, trip, receipt):
    job = session.get(PlanningJob, receipt.job_id)
    revision = requirements.get_revision(session, trip, receipt.requirement_revision) if receipt.requirement_revision else None
    metadata = revision.document.get(pending_periods.DOCUMENT_KEY, {}) if revision else {}
    return {"job": jobs.job_view(session, job), "added_items": receipt.added_items,
            "requirement_revision": receipt.requirement_revision,
            "free_period_notices": metadata["notices"] if metadata.get("arrange_card_id") == receipt.card_id else []}


@router.post("/submit")
def submit(body: Submit, factory: Factory):
    session = factory.session
    with transaction(session):
        trip = factory.trip(lock=True)
        receipt = session.get(ArrangeReceipt, (trip.trip_id, body.card_id))
        if receipt and receipt.submission_id == body.submission_id:
            return result(session, trip, receipt)
        anchor, previous_version, _ = body.card_id.split(".")
        if receipt or version(session, trip) != previous_version:
            raise RequirementError(409, "arrange_card_stale", card=factory.card(trip, Inputs()).view)
        try:
            now = datetime.strptime(anchor, "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
        except ValueError as error:
            raise RequirementError(422, "invalid_arrange_card") from error
        card = factory.card(trip, body.inputs, now)
        if card.view["card_id"] != body.card_id:
            raise RequirementError(409, "arrange_card_stale", card=card.view)
        if not card.view["can_submit"]:
            raise RequirementError(422, "arrange_inputs_incomplete", card=card.view)
        # 游客采纳的是“这一组”，推荐前已核对时段放得下，记为必去/必吃，生成时不再按节奏上限删减（用户 11-29 定）。
        added = [{**row, "priority": "must", "rank": None} for row in card.view["adoption_preview"]["add_items"]]
        if card.view["state"] != "ready":
            if card.conditions.changes:
                patch = requirements.apply_changes(session, trip, trip.requirement_revision, card.conditions.changes,
                                                   arrange_card=True, arrange_card_id=body.card_id, defer_adjustment=True)
                if patch.rejected or patch.missing_key_requirements:
                    raise RequirementError(422, "arrange_inputs_incomplete")
            for item in added:
                workspace.put_item(session, trip.trip_id, factory.owner, item["item_id"], BasketItemWrite(
                    expected_revision=trip.basket_revision, priority="must"), source="assistant_recommended")
            workspace.confirm_interests(session, trip.trip_id, factory.owner, trip.basket_revision)
        key = sha256(f"{body.card_id}/{body.submission_id}".encode()).hexdigest()
        job, _ = jobs.create_job(session, trip.trip_id, factory.owner, CreateJob(kind="initial", idempotency_key=f"arrange:{key}"))
        receipt = ArrangeReceipt(trip_id=trip.trip_id, card_id=body.card_id, submission_id=body.submission_id,
                                 job_id=job.job_id, added_items=added, requirement_revision=trip.requirement_revision)
        session.add(receipt)
        session.flush()
        return result(session, trip, receipt)
