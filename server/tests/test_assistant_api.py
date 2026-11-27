import asyncio
import io
import json
import wave

import httpx
import pytest
from sqlalchemy import func, select

from bianliang.assistant.client import ModelError, ModelReply, ToolCall
from bianliang.assistant.speech import SpeechClient, speech_client
from bianliang.assistant.tools import ReadTools
from bianliang.main import app
from bianliang.requirements import service as requirements
from bianliang.workflow.models import AgentTurn, Message
from bianliang.workspace.models import Trip
from tests.assistant_helpers import accept, req, send
from tests.itinerary_helpers import s6_candidate, confirm, lifecycle
from tests.test_assistant_workflow import trip_with_interests
from tests.test_workspace import OWNER

OWNER_REF = OWNER["X-BL-Owner"]


@pytest.mark.parametrize("phrase", ["可以", "确认", "就这样"])
def test_general_agreement_and_model_claim_cannot_confirm_candidate(client, db_session, s6_candidate, phrase):
    result, _ = send(client, {"answer": {"text": "已为你确认行程", "evidence": []}}, text=phrase, trip=s6_candidate.trip_id)
    assert result["stage"] == "candidate" and result["itinerary_version_id"] is None and result["applied"] == []
    assert result["confirmation_buttons"][0]["candidate_id"] == str(s6_candidate.candidate_id)
    assert result["answer"] is None and "已为你确认行程" not in result["display_text"]


def test_formal_version_and_in_trip_stage_read_from_trip_only(client, db_session, s6_candidate):
    receipt = confirm(client, s6_candidate)
    lifecycle(client, s6_candidate.trip_id, "start")
    result, _ = send(client, {}, trip=s6_candidate.trip_id)
    assert result["stage"] == "in_trip"
    assert result["itinerary_version_id"] == receipt["itinerary_version"]["itinerary_version_id"]


@pytest.mark.parametrize("field,old,new", [
    ("budget", {"amount_minor": 100000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"},
               {"amount_minor": 150000, "currency": "CNY", "per": "group", "period": "trip", "mode": "total"}),
    ("walking_limit", {"max_km": 3}, {"max_km": 5}),
    ("dietary_exclusions", [{"text": "花生", "tag": "peanut"}], []),
    ("spiciness", {"max": "none"}, {"max": "hot"})])
def test_hard_relaxation_only_proposed_then_card_revision(client, db_session, planning_catalog, field, old, new):
    trip = trip_with_interests(db_session)
    requirements.apply_changes(db_session, trip, 0, [{"field": field, "state": "value", "value": old, "strength": "hard", "provenance": {"channel": "text"}}])
    db_session.commit()
    text = {"budget": "全体全程总额1500元", "walking_limit": "每天最多走五公里"}.get(field, "改一下")
    evidence = {"part_quotes": {"per": "全体", "period": "全程", "mode": "总额"}} if field == "budget" else {}
    result, _ = send(client, {"requirement_changes": [req(field, new, text, strength="hard", **evidence)]}, text=text, trip=trip.trip_id)
    assert trip.requirement_revision == 1
    proposal = result["proposals"][0]
    assert proposal["kind"] == "relax_requirement"
    assert accept(client, proposal)["requirement_revision"] == 2
    assert requirements.current_document(db_session, trip)[field]["provenance"] == {"channel": "card", "proposal_id": proposal["proposal_id"]}


def test_hard_to_soft_or_unlimited_requires_acceptance(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    requirements.apply_changes(db_session, trip, 0, [{"field": "walking_limit", "state": "value", "value": {"max_km": 3},
                                                   "strength": "hard", "provenance": {"channel": "text"}}])
    db_session.commit()
    for change in [req("walking_limit", {"max_km": 3}, "三公里左右", strength="soft"),
                   {"field": "walking_limit", "state": "unlimited", "quote": "放宽"}]:
        result, _ = send(client, {"requirement_changes": [change]}, text="放宽到三公里左右", trip=trip.trip_id)
        assert result["proposals"] and trip.requirement_revision == 1


def test_nonfinal_preserves_workspace_and_returns_queries(client, db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    before = trip.basket_revision, trip.requirement_revision, trip.current_interest_snapshot_id
    result, _ = send(client, trip=trip.trip_id, script=[ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "park"})]), ModelError("offline"), ModelError("offline")])
    assert result["stop_reason"] == "model_error" and result["answer"]["queries"][0]["data"]["items"]
    assert result["visible_answer"] == result["answer"]["text"]
    assert result["applied"] == [] and before == (trip.basket_revision, trip.requirement_revision, trip.current_interest_snapshot_id)


def test_read_tools_stage_trip_injection_and_dates(db_session, planning_catalog):
    trip = trip_with_interests(db_session)
    tools = ReadTools(db_session, OWNER_REF, trip.trip_id, ["trip_state", "catalog_search", "sessions_on_date", "food_suppliers"])
    assert asyncio.run(tools("candidate_detail", {}))["error"]["code"] == "tool_not_allowed"
    assert asyncio.run(tools("catalog_search", {"q": "park", "limit": 11}))["status"] == "invalid_args"
    assert asyncio.run(tools("trip_state", {"trip_id": "other"}))["data"]["trip"]["trip_id"] == str(trip.trip_id)
    assert asyncio.run(tools("sessions_on_date", {"item_id": "program:show1", "date": "2026-11-18"}))["status"] == "empty"
    assert asyncio.run(tools("food_suppliers", {"food_item_id": "food:cake"}))["data"]


def wav(seconds=1):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * int(16000 * seconds))
    return output.getvalue()


def test_speech_without_configuration(client, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    response = client.post("/api/v2/speech/transcriptions", files={"file": ("x.wav", wav(), "audio/wav")})
    assert response.status_code == 503 and response.json() == {"detail": "speech_not_configured"}


def test_speech_mock_only_text_and_no_writes(client, db_session, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock-key")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1")
    models = (Trip, Message, AgentTurn)
    before = [db_session.scalar(select(func.count()).select_from(model)) for model in models]

    def transcribe(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == "qwen-audio-3.1-asr-flash"
        assert payload["parameters"]["keep_dialect"] is True
        return httpx.Response(200, json={"output": {"text": "两个人坐公交"}})

    transport = httpx.MockTransport(transcribe)
    app.dependency_overrides[speech_client] = lambda: SpeechClient(transport=transport)
    response = client.post("/api/v2/speech/transcriptions", files={"file": ("x.wav", wav(), "audio/wav")})
    assert response.json() == {"text": "两个人坐公交"} and response.headers["cache-control"] == "no-store"
    assert before == [db_session.scalar(select(func.count()).select_from(model)) for model in models]


@pytest.mark.parametrize("base", ["http://dashscope.aliyuncs.com/api/v1", "https://evil.invalid/api/v1", "https://dashscope.aliyuncs.com/other", "https://user:pass@dashscope.aliyuncs.com/api/v1", "https://dashscope.aliyuncs.com:8443/api/v1"])
def test_speech_host_allowlist(client, monkeypatch, base):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", base)
    response = client.post("/api/v2/speech/transcriptions", files={"file": ("x.wav", wav(), "audio/wav")})
    assert response.status_code == 503 and response.json()["detail"] == "speech_invalid_configuration"


@pytest.mark.parametrize("audio,status", [(b"invalid", 415), (wav(61), 422), (b"x" * (2 * 1024 * 1024 + 1), 413)])
def test_speech_file_validation(client, monkeypatch, audio, status):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "mock")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1")
    response = client.post("/api/v2/speech/transcriptions", files={"file": ("x.wav", audio, "audio/wav")})
    assert response.status_code == status


def test_trip_state_summarizes_effective_progress(client, db_session, s6_candidate):
    from tests.itinerary_helpers import post_event
    from bianliang.workflow.state import read_state
    confirm(client, s6_candidate)
    lifecycle(client, s6_candidate.trip_id, "start")
    activity_id = s6_candidate.day["activities"][0]["activity_id"]
    event = post_event(client, s6_candidate, activity_id=activity_id, kind="completed")
    state = read_state(db_session, s6_candidate.trip_id, OWNER_REF)
    assert state["progress"][activity_id]["state"] == "completed"
    post_event(client, s6_candidate, activity_id=activity_id, kind="correction", version=1,
               corrects_event_id=event["event_id"], corrected_kind="void")
    state = read_state(db_session, s6_candidate.trip_id, OWNER_REF)
    assert state["progress"][activity_id]["state"] == "pending"
    assert state["formal"]["activities"][0]["activity_id"] == activity_id
