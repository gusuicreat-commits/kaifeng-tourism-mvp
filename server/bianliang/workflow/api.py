import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from bianliang.assistant.client import OpenAICompatibleClient
from bianliang.workspace.api import DatabaseSession, OwnerRef, transaction
from bianliang.workflow.proposals import confirm_proposal
from bianliang.workflow.schemas import ConfirmProposal, SendMessage
from bianliang.workflow.service import conversation_view, send_message
from bianliang.workflow.stop_adjustments import StopAdjustment, StopAdjustmentResult, apply_stop_adjustment

router = APIRouter(prefix="/api/v2", tags=["assistant"])


@router.post("/trips/{trip_id}/adjustments", response_model=StopAdjustmentResult)
def adjust_stop(trip_id: UUID, body: StopAdjustment, owner: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return apply_stop_adjustment(session, trip_id, owner, body)


def get_model_client():
    return OpenAICompatibleClient()


@router.post("/assistant/messages")
def messages(body: SendMessage, owner: OwnerRef, session: DatabaseSession,
                   client: Annotated[object, Depends(get_model_client)]):
    with transaction(session):
        return asyncio.run(send_message(session, owner, body, client))


@router.get("/assistant/conversations/{conversation_id}")
def conversation(conversation_id: UUID, owner: OwnerRef, session: DatabaseSession):
    return conversation_view(session, conversation_id, owner)


@router.post("/trips/{trip_id}/proposals/{proposal_id}/confirm")
def proposals(trip_id: UUID, proposal_id: UUID, body: ConfirmProposal, owner: OwnerRef, session: DatabaseSession):
    with transaction(session):
        return confirm_proposal(session, trip_id, proposal_id, owner, body)
