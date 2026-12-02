import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from bianliang.assistant.client import ModelReply, ScriptedModelClient, ToolCall
from bianliang.assistant.live_check import run_case
from bianliang.assistant.tools import ReadTools, provider_result
from bianliang.jobs.models import PlanningJob
from bianliang.providers.schemas import ProviderError, ProviderResult, Source
from bianliang.requirements import service as requirements
from bianliang.workflow.models import AgentTurn
from bianliang.workflow.schemas import SendMessage
from bianliang.workflow.service import send_message
from bianliang.workflow.state import allowed_tools, read_state
from bianliang.workspace.models import Trip
from tests.assistant_helpers import req, send
from tests.planning_helpers import document, enqueue, worker
from tests.test_assistant_workflow import trip_with_interests
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]


def test_real_trip_change_during_model_call_stops_without_applying(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    # An independent supported text write simulates another card/worker transaction.
    def change(messages, tools):
        requirements.apply_changes(db_session, trip, 0, [{"field": "party", "state": "value", "value": {"size": 4}, "provenance": {"channel": "text"}}])
        return {"requirement_changes": [req("party", {"size": 2}, "两人")]}
    response, _ = send(client, script=[change], trip=trip.trip_id, text="两人")
    assert response["stop_reason"] == "version_changed" and response["applied"] == []
    assert requirements.current_document(db_session, trip)["party"]["value"]["size"] == 4


@pytest.mark.parametrize("business,expected", [("need_facts", "collect"), ("need_user_info", "collect"), ("proven_conflict", "conflict")])
def test_completed_business_results_control_stage(db_session, planning_catalog, planning_sessions, business, expected):
    from bianliang.jobs.state import transition
    trip = trip_with_interests(db_session)
    job = enqueue(db_session, [], trip_id=trip.trip_id)
    transition(job, "preparing", reason="test")
    transition(job, "solving", reason="test")
    transition(job, "reviewing", reason="test")
    transition(job, "succeeded", reason="test", business_result=business)
    db_session.commit()
    assert read_state(db_session, trip.trip_id, OWNER_REF)["stage"] == expected
    names = allowed_tools(expected)
    assert ("conflict_report" in names) == (expected == "conflict")
    assert "trip_state" in names and "candidate_detail" not in names


def provider(status="ok", expires=None):
    from uuid import uuid4
    return ProviderResult(provider="qweather", capability="weather_daily", params={"date": "2026-11-17"},
        status=status, data={"weather": None} if status == "ok" else None,
        fetched_at=datetime.now(UTC), valid_until=expires, source=Source(name="fixture", endpoint_path="/weather"),
        error=None if status in ("ok", "empty") else ProviderError(code=status, retryable=False),
        from_cache=False, snapshot_id=uuid4())


@pytest.mark.parametrize("status,expected", [("ok", "ok"), ("empty", "empty"), ("not_configured", "unavailable"), ("timeout", "unavailable")])
def test_provider_statuses_remain_distinct(status, expected):
    result = provider_result(provider(status))
    assert result["status"] == expected
    if status not in ("ok", "empty"):
        assert result["error"]["code"] == status
    assert result["data"] is None or result["data"]["weather"] is None


def test_expired_evidence_not_reused():
    result = provider_result(provider(expires=datetime.now(UTC) - timedelta(seconds=1)))
    assert result["status"] == "unavailable" and result["data"] is None and result["error"]["code"] == "expired"


def test_external_tool_adapter_parameters_are_validated(db_session):
    received = []
    async def query(name, args):
        received.append((name, args))
        return provider()
    tools = ReadTools(db_session, OWNER_REF, None, ["weather", "route_estimate", "hotel_search"], provider_query=query)
    assert asyncio.run(tools("weather", {"place_id": "p", "date": "2026-11-17"}))["status"] == "ok"
    assert received[0][1]["date"] == date(2026, 11, 17)
    assert asyncio.run(tools("route_estimate", {"from_place_id": "a", "to_place_id": "b", "mode": "walk", "date": "2026-11-17"}))["gaps"][0]["field"] == "time"
    assert asyncio.run(tools("hotel_search", {"check_in": "2026-11-17", "check_out": "2026-11-16", "adults": 2}))["status"] == "invalid_args"
    assert len(received) == 1


def test_live_runner_with_scripted_client(planning_sessions, capsys):
    case = {"name": "local", "messages": ["你好"]}
    asyncio.run(run_case(planning_sessions, case, ScriptedModelClient([{}])))
    assert "local/1 | browse | final" in capsys.readouterr().out


def test_standalone_worker_registers_cross_module_foreign_keys(test_database):
    import os
    import subprocess
    import sys
    result = subprocess.run([sys.executable, "-c", "from bianliang.jobs.worker import Worker; from bianliang.db import Base; print([table.name for table in Base.metadata.sorted_tables])"],
        env={**os.environ, "BL_DATABASE_URL": test_database}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert all(name in result.stdout for name in ("conversations", "content_change_sets", "content_changes"))
    assert not result.stderr


def test_tool_receipts_store_summary_and_digest(client, db_session, planning_catalog):
    response, _ = send(client, script=[ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-11-17"})]), {}])
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    assert len(turn.tool_calls[0]["result_digest"]) == 64
    assert "description" not in turn.tool_calls[0]["result"]["data"]
    assert "description" not in turn.context_digest


def test_place_arguments_accept_catalog_item_ids(db_session):
    # catalog_search 只返回 item_id；路程、天气工具要能直接用它（节目、店铺按其所在地点）。
    from tests.planning_helpers import PlanningCatalog
    from bianliang.assistant.tools import resolve_place
    catalog = PlanningCatalog(db_session)
    catalog.place("garden")
    catalog.place("stage_x", parent="garden", catalog=False)
    catalog.program("show_x", place_id="stage_x")
    catalog.vendor("shop_x", "garden")
    db_session.flush()
    assert resolve_place(db_session, "garden").place_id == "garden"
    assert resolve_place(db_session, "place:garden").place_id == "garden"
    assert resolve_place(db_session, "program:show_x").place_id == "stage_x"
    assert resolve_place(db_session, "vendor:shop_x").place_id == "garden"
    assert resolve_place(db_session, "place:missing") is None and resolve_place(db_session, "nope") is None
