import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select

from bianliang.assistant.client import ScriptedModelClient
from bianliang.workflow.models import AgentTurn, ChangeProposal, Conversation
from bianliang.workflow.proposals import confirm_proposal
from bianliang.workflow.schemas import ConfirmProposal, SendMessage
from bianliang.workflow.service import send_message
from bianliang.workspace.models import InterestSnapshot, Trip
from tests.assistant_helpers import interest, search_catalog

OWNER = "assistant-concurrent"


def proposed(sessions):
    result = {"interest_changes": [interest()], "groups": [{"group_key": "conditional-add",
        "premise": {"kind": "session_exists", "item_id": "program:show1", "date": "2026-11-17",
                    "window_start": "09:00", "window_end": "11:00"},
        "actions": [{"kind": "interest_changes", "index": 0}]}]}
    with sessions.begin() as session:
        return asyncio.run(send_message(session, OWNER, SendMessage(event_id="seed", text="加进去",
                page_context={"route": "/place/park", "item_id": "place:park"}),
                ScriptedModelClient([search_catalog("show1"), result])))


def test_initial_message_race_returns_one_original_receipt(planning_database):
    sessions, barrier = planning_database, Barrier(2)
    model = ScriptedModelClient([{"interest_changes": [interest()]}])
    body = SendMessage(event_id="same-initial-event", text="加进去", page_context={"route": "/place/park", "item_id": "place:park"})
    def run():
        barrier.wait(timeout=5)
        with sessions.begin() as session:
            return asyncio.run(send_message(session, OWNER, body, model))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: run(), range(2)))
    assert first == second and len(model.calls) == 1
    with sessions() as session:
        for table in (Conversation, AgentTurn, InterestSnapshot, Trip):
            assert session.scalar(select(func.count()).select_from(table)) == 1
        assert session.scalar(select(func.count()).select_from(ChangeProposal)) == 0


def test_proposal_confirmation_race_replays_same_snapshot(planning_database):
    sessions, barrier = planning_database, Barrier(2)
    response = proposed(sessions)
    row = response["proposals"][0]
    body = ConfirmProposal(idempotency_key="same", expected_basket_revision=0,
                           expected_interest_snapshot_id=None, expected_requirement_revision=0)
    def run():
        barrier.wait(timeout=5)
        with sessions.begin() as session:
            return confirm_proposal(session, UUID(row["trip_id"]), UUID(row["proposal_id"]), OWNER, body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: run(), range(2)))
    assert first == second
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(InterestSnapshot)) == 1


def test_competing_confirmation_keys_accept_at_most_once(planning_database):
    sessions, barrier = planning_database, Barrier(2)
    row = proposed(sessions)["proposals"][0]
    def run(key):
        barrier.wait(timeout=5)
        try:
            with sessions.begin() as session:
                confirm_proposal(session, UUID(row["trip_id"]), UUID(row["proposal_id"]), OWNER,
                    ConfirmProposal(idempotency_key=key, expected_basket_revision=0,
                        expected_interest_snapshot_id=None, expected_requirement_revision=0))
            return "accepted"
        except HTTPException as error:
            return error.detail
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ("one", "two")))
    assert sorted(results) == ["accepted", "proposal_not_open"]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(InterestSnapshot)) == 1
