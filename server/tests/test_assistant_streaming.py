import asyncio
import json
import selectors
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from bianliang.assistant.agent import run_agent
from bianliang.assistant.client import ModelError, OpenAICompatibleClient, ToolCall
from bianliang.assistant.loop import FORMAT_REPAIR_TEXT, TRUNCATED_TEXT
from bianliang.planning.show_durations import show_model_batch
from bianliang.planning.visit_durations import model_batch
from bianliang.workflow.models import AgentTurn, Message, WorkflowRun
from bianliang.workflow.schemas import SendMessage
from bianliang.workflow.service import send_message
from scripts.agent_latency import hourly_latency
from tests.test_workspace import OWNER


SECRET = "mock-stream-secret"
USAGE = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
DONE = b"data: [DONE]\n\n"


class VirtualSelector(selectors.DefaultSelector):
    now = 0.0

    def select(self, timeout=None):
        if timeout is not None:
            self.now += timeout
        return super().select(0)


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        self.virtual = VirtualSelector()
        super().__init__(self.virtual)

    def time(self):
        return self.virtual.now


def virtual_run(coroutine):
    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        return runner.run(coroutine)


class FakeStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for delay, chunk in self.chunks:
            if delay:
                await asyncio.sleep(delay)
            yield chunk

    async def aclose(self):
        self.closed = True


def packet(value):
    return b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\n\n"


def delta(**values):
    return packet({"choices": [{"index": 0, "delta": values}]})


def sse(*chunks, request_id="fake-request"):
    stream = FakeStream(chunks)
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8", "x-request-id": request_id},
                          stream=stream, extensions={"test_stream": stream})


def text_stream(text="{}", *, delay=0, usage=USAGE):
    return sse((delay, delta(content=text)), (0, packet({"choices": [], "usage": usage})), (0, DONE))


def provider(*responses):
    calls, queue = [], iter(responses)

    async def respond(request):
        calls.append(json.loads(request.content))
        response = next(queue)
        if isinstance(response, Exception):
            raise response
        return response

    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key=SECRET, model="qwen3.7-plus",
                                    transport=httpx.MockTransport(respond))
    return client, calls


async def turn(db_session, client, *, diagnostics=None, **options):
    body = SendMessage(event_id=uuid4().hex, text="问题标记不应出现在调用记录")
    response = await send_message(db_session, OWNER["X-BL-Owner"], body, client,
                                  diagnostics=diagnostics,
                                  budgets={"clock": asyncio.get_running_loop().time, **options})
    record = db_session.get(AgentTurn, UUID(response["turn_id"]), populate_existing=True)
    return response, record


@pytest.mark.parametrize("pieces,expected", [(["你", "好"], "你好"), (['{"planning_', 'request": false}'], '{"planning_request": false}')])
def test_streams_content_split_across_events_and_network_chunks(pieces, expected):
    encoded = delta(content=pieces[0])
    split = encoded.find(pieces[0].encode()) + 1
    wire = sse((0, encoded[:split]), (0, encoded[split:] + delta(content=pieces[1])),
               (0, packet({"choices": [], "usage": USAGE})), (0, DONE))
    client, calls = provider(wire)
    reply = asyncio.run(client.complete([], [], json_object=True))
    assert reply.final == expected and reply.usage == USAGE and not reply.tool_calls
    assert calls[0]["stream"] is True and calls[0]["stream_options"] == {"include_usage": True}
    assert calls[0]["response_format"] == {"type": "json_object"} and calls[0]["enable_thinking"] is False
    assert wire.extensions["test_stream"].closed


def tool_stream():
    return sse((1, delta(tool_calls=[
        {"index": 1, "id": "call_", "function": {"name": "catalog_", "arguments": '{"item_id":'}},
        {"index": 0, "id": "search", "function": {"name": "catalog_search", "arguments": '{"q":"pa'}},
    ])), (1, delta(tool_calls=[
        {"index": 0, "function": {"arguments": 'rk"}'}},
        {"index": 1, "id": "detail", "function": {"name": "detail", "arguments": '"place:park"}'}},
    ])), (0, packet({"choices": [], "usage": USAGE})), (0, DONE))


def test_joins_interleaved_tool_calls_in_index_order():
    client, _ = provider(tool_stream())
    reply = virtual_run(client.complete([], [{"type": "function"}]))
    assert reply.final is None and reply.usage == USAGE
    assert reply.tool_calls == [ToolCall("catalog_search", {"q": "park"}, "search"),
                                ToolCall("catalog_detail", {"item_id": "place:park"}, "call_detail")]


def test_sse_accepts_finish_reason_without_done_and_rejects_truncated_stream():
    finished = sse((0, delta(content="{}")), (0, packet({"choices": [{"finish_reason": "stop"}]})))
    client, _ = provider(finished, sse((0, delta(content="{}"))))
    assert asyncio.run(client.complete([], [])).final == "{}"
    with pytest.raises(ModelError, match="model_stream_incomplete"):
        asyncio.run(client.complete([], []))


def test_client_pool_reused_during_turn_and_closed_across_loops(monkeypatch):
    client, calls = provider(text_stream("bad"), text_stream(), text_stream())
    sessions = []
    original = httpx.AsyncClient

    def create(*args, **kwargs):
        http = original(*args, **kwargs)
        sessions.append((asyncio.get_running_loop(), http))
        return http

    monkeypatch.setattr(httpx, "AsyncClient", create)
    for _ in range(2):
        assert asyncio.run(run_agent(client, {"versions": {}}, [], None, lambda: {})).stop_reason == "final"
    assert len(calls) == 3 and len(sessions) == 2
    assert sessions[0][0] is not sessions[1][0]
    assert all(loop.is_closed() and http.is_closed for loop, http in sessions)


@pytest.mark.parametrize("estimator,identity_key,identity,minutes", [
    (model_batch, "place_id", "park", 60), (show_model_batch, "program_id", "show", 15),
])
def test_estimator_contract_works_with_sse_and_json_fallback(estimator, identity_key, identity, minutes):
    output = json.dumps({identity: {"minutes": minutes, "explanation": "按类型估计"}})
    non_sse = httpx.Response(200, json={"choices": [{"message": {"content": output}}], "usage": USAGE})
    client, calls = provider(text_stream(output), non_sse, text_stream(output, delay=4))
    contexts = [{identity_key: identity}]
    streamed = virtual_run(estimator(client, contexts))
    assert streamed == virtual_run(estimator(client, contexts))
    assert streamed[identity]["minutes"] == minutes and streamed[identity]["basis"] == "model_estimate"
    assert virtual_run(estimator(client, contexts)) == {}
    assert all(call["response_format"] == {"type": "json_object"} for call in calls)
    assert all("max_tokens" not in call for call in calls)


@pytest.mark.parametrize("estimator,identity_key,minutes", [
    (model_batch, "place_id", 60), (show_model_batch, "program_id", 15),
])
def test_estimator_accepts_batch_above_assistant_cap(estimator, identity_key, minutes):
    identities = [f"item_{index}" for index in range(10)]
    output = json.dumps({identity: {"minutes": minutes, "explanation": "依据同类项目估时。" * 8}
                         for identity in identities}, ensure_ascii=False)
    client, calls = provider(text_stream(output))
    result = virtual_run(estimator(client, [{identity_key: identity} for identity in identities]))
    assert list(result) == identities and "max_tokens" not in calls[0]


def overlong_stream():
    return sse(*((1.5, delta(content="析" * 100)) for _ in range(15)), (0, DONE))


def test_local_output_cap_closes_stream_and_repairs_within_15_seconds(db_session):
    wire = overlong_stream()
    client, calls = provider(wire, text_stream(delay=2))
    diagnostics = {}
    response, stored = virtual_run(turn(db_session, client, diagnostics=diagnostics))
    first, repair = diagnostics["model_calls"]
    assert response["stop_reason"] == "final" and stored.latency_ms == 12500
    assert wire.extensions["test_stream"].closed
    assert [row["status"] for row in stored.model_calls] == ["output_cap", "ok"]
    assert stored.model_calls[0]["output_tokens"] == 600
    assert stored.usage["completion_tokens"] == USAGE["completion_tokens"]
    assert (first["output_tokens"], first["output_length"], first["finish_reason"]) == (600, 600, None)
    assert first["usage"]["completion_tokens_estimated"] is True
    assert repair["purpose"] == "format" and stored.result == {}
    assert [call["max_tokens"] for call in calls] == [600, 600]
    assert "tools" in calls[0] and "tools" not in calls[1]
    assert calls[1]["response_format"] == {"type": "json_object"}
    assert calls[1]["messages"][-1]["content"] == FORMAT_REPAIR_TEXT + TRUNCATED_TEXT
    assert sum(row["output_caps"] for row in hourly_latency(db_session.connection())) == 1


@pytest.mark.parametrize("trailing,status", [("", "ok"), ("析" * 650, "output_cap")])
def test_complete_result_after_analysis_is_used_without_repair(db_session, trailing, status):
    result = {"planning_request": False}
    prefix = "先分析用户提供的时间。" * 10
    client, calls = provider(text_stream(prefix + json.dumps(result) + trailing))
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == "final" and stored.result == result
    assert len(calls) == 1 and stored.model_calls[0]["status"] == status


@pytest.mark.parametrize("content,needs_repair", [("分析过程，尚未输出。", True), ("分析过程。\n{}", False)])
@pytest.mark.parametrize("streaming", [True, False])
def test_server_length_uses_complete_result_or_repairs(db_session, content, needs_repair, streaming):
    usage = {**USAGE, "completion_tokens": 600, "total_tokens": 612}
    if streaming:
        first = sse((0, delta(content=content)), (0, packet({"choices": [{"finish_reason": "length"}]})),
                    (0, packet({"choices": [], "usage": usage})), (0, DONE))
    else:
        first = httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "length"}],
                                          "usage": usage})
    client, calls = provider(first, text_stream())
    diagnostics = {}
    response, stored = virtual_run(turn(db_session, client, diagnostics=diagnostics))
    assert response["stop_reason"] == "final" and len(calls) == (2 if needs_repair else 1)
    row = stored.model_calls[0]
    assert (row["status"], row["output_tokens"]) == ("output_cap", 600)
    assert diagnostics["model_calls"][0]["finish_reason"] == "length"


def test_capped_format_repair_stops_after_one_attempt(db_session):
    client, calls = provider(overlong_stream(), overlong_stream())
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == "invalid_output" and len(calls) == 2
    assert [row["status"] for row in stored.model_calls] == ["output_cap", "output_cap"]
    assert len(stored.usage["corrections"]) == 1


def test_output_cap_executes_only_complete_tool_calls(db_session, planning_catalog):
    wire = sse((0, delta(tool_calls=[
        {"index": 0, "id": "search", "function": {"name": "catalog_search", "arguments": '{"q":"pa'}},
        {"index": 1, "id": "detail", "function": {"name": "catalog_detail", "arguments": '{"item_id":'}},
    ])), (0, delta(tool_calls=[{"index": 0, "function": {"arguments": 'rk"}'}}])),
        (0, delta(content="析" * 650)), (0, DONE))
    client, calls = provider(wire, text_stream())
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == "final" and len(calls) == 2
    assert [row["status"] for row in stored.model_calls] == ["output_cap", "ok"]
    assert [(call["name"], call["status"]) for call in stored.tool_calls] == [("catalog_search", "ok")]
    assert calls[1]["messages"][-1]["tool_call_id"] == "search" and "tools" in calls[1]


def test_first_token_timeout_ignores_role_reasoning_and_keepalive_and_retries(db_session):
    delayed = sse((1, delta(role="assistant")), (3, b": heartbeat\n\n"),
                  (3, delta(reasoning_content="thinking")), (2, delta(content="{}")))
    client, calls = provider(delayed, text_stream(delay=1))
    response, stored = virtual_run(turn(db_session, client))
    first, second = stored.model_calls
    assert response["stop_reason"] == "final" and calls[0] == calls[1] and delayed.extensions["test_stream"].closed
    assert first == {"index": 0, "purpose": "normal", "start_ms": 0, "started_at": first["started_at"],
                     "first_token_ms": None, "latency_ms": 8000, "status": "first_token_timeout", "retry": False,
                     "streaming": True, "http_status": 200, "request_id": "fake-request", "output_length": 0,
                     "output_preview": "", "model_name": "qwen3.7-plus", "input_tokens": None, "output_tokens": None}
    assert (second["index"], second["purpose"], second["retry"], second["start_ms"], second["first_token_ms"]) == (
        1, "retry", True, 8000, 1000)
    assert (second["status"], second["input_tokens"], second["output_tokens"]) == ("ok", 12, 4)
    assert stored.usage == USAGE
    assert db_session.scalars(select(Message.role)).all().count("user") == 1


def test_stall_after_output_retries_and_preserves_partial_metrics(db_session):
    delayed = sse((1, delta(content="{")), (1, packet({"usage": USAGE})), (8, delta(content="}")))
    client, calls = provider(delayed, text_stream())
    response, stored = virtual_run(turn(db_session, client))
    stalled, retried = stored.model_calls
    assert response["stop_reason"] == "final" and calls[0] == calls[1]
    assert (stalled["status"], stalled["first_token_ms"], stalled["latency_ms"]) == ("stall_timeout", 1000, 9000)
    assert stalled["output_preview"] == "{" and stalled["output_length"] == 1 and delayed.extensions["test_stream"].closed
    assert stalled["input_tokens"] == 12 and stalled["output_tokens"] == 4 and stored.usage == USAGE
    assert retried["status"] == "ok" and retried["retry"]


def test_two_timeouts_return_unresponsive_message(db_session):
    client, calls = provider(text_stream(delay=9), text_stream(delay=9))
    response, stored = virtual_run(turn(db_session, client))
    assert len(calls) == 2 and [row["status"] for row in stored.model_calls] == ["first_token_timeout"] * 2
    assert response["stop_reason"] == "model_unresponsive" and response["applied"] == []
    assert "请稍后再发一次" in response["display_text"]
    assert "查询超时" not in response["display_text"]


def test_tool_results_are_preserved_without_retrying_after_timeout(db_session, planning_catalog):
    client, calls = provider(tool_stream(), text_stream(delay=9))
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == "model_unresponsive" and len(calls) == 2
    assert response["answer"]["queries"][0]["data"]["items"]
    assert response["applied"] == [] and len(stored.tool_calls) == 2
    assert [row["status"] for row in stored.model_calls] == ["ok", "first_token_timeout"]
    assert not any(row["retry"] for row in stored.model_calls)


@pytest.mark.parametrize("count,latency,status,stop", [(5, 25000, "ok", "final"), (9, 40000, "budget_cut", "time_budget")])
def test_continuous_output_obeys_only_turn_budget(db_session, count, latency, status, stop):
    wire = sse((5, delta(content="{")), *((5, delta(content=" ")) for _ in range(count - 2)),
               (5, delta(content="}")), (0, DONE))
    client, calls = provider(wire)
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == stop and len(calls) == 1 and wire.extensions["test_stream"].closed
    row = stored.model_calls[0]
    assert (row["status"], row["first_token_ms"], row["latency_ms"]) == (status, 5000, latency)
    if stop == "time_budget":
        assert "查询超时" in response["display_text"] and row["output_length"] > 0


def test_http_error_and_connection_error_audit_differ(db_session):
    error = httpx.Response(503, json={"detail": SECRET}, headers={"request-id": "failure-id"})
    client, calls = provider(error)
    response, stored = virtual_run(turn(db_session, client))
    row = stored.model_calls[0]
    assert response["stop_reason"] == "model_error" and len(calls) == 1
    assert (row["status"], row["http_status"], row["request_id"], row["output_length"]) == (
        "model_error", 503, "failure-id", 0)
    assert SECRET not in json.dumps(stored.model_calls)
    client, calls = provider(httpx.ConnectError(SECRET), text_stream())
    response, stored = virtual_run(turn(db_session, client))
    assert response["stop_reason"] == "final" and calls[0] == calls[1]
    assert stored.model_calls[0]["http_status"] is None and stored.model_calls[0]["status"] == "model_error"
    assert stored.model_calls[1]["retry"]


def test_format_audit_stores_redacted_prefix_and_no_payloads(db_session):
    output = "字" * 195 + SECRET + "长度部分" * 100
    broken = sse((0, delta(content=output[:201])), (0, delta(content=output[201:])), (0, DONE), request_id=SECRET)
    fallback = httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}], "usage": USAGE})
    client, calls = provider(broken, fallback)
    response, stored = virtual_run(turn(db_session, client))
    normal, repair = stored.model_calls
    assert response["stop_reason"] == "final" and calls[1]["response_format"] == {"type": "json_object"}
    assert normal["status"] == "invalid_output" and normal["request_id"] == "[REDACTED]"
    assert normal["output_length"] == len(output) and normal["output_preview"] == ("字" * 195 + "[REDACTED]")[:200]
    assert (repair["purpose"], repair["status"], repair["streaming"], repair["first_token_ms"]) == ("format", "ok", False, 0)
    audit = json.dumps(stored.model_calls, ensure_ascii=False)
    for excluded in (SECRET, "问题标记", "messages", "Authorization", "raw_final_output", "长度部分"):
        assert excluded not in audit


@pytest.mark.parametrize(("output", "expected"), [
    ('{"quote":"问题标记不应出现在调用记录","bad":}', [{"loc": [], "type": "json_invalid"}]),
    (json.dumps({f"问题标记不应出现在调用记录{index}": index for index in range(12)}, ensure_ascii=False),
     [{"loc": [], "type": "extra_forbidden"}] * 10),
    ('{"groups":{}}', [{"loc": ["groups"], "type": "list_type"}]),
])
def test_invalid_output_reports_bounded_errors_without_echoed_text(db_session, output, expected):
    fallback = httpx.Response(200, json={"choices": [{"message": {"content": output}}], "usage": USAGE})
    client, _ = provider(text_stream(output), fallback)
    diagnostics = {}

    response, stored = virtual_run(turn(db_session, client, diagnostics=diagnostics))

    assert response["stop_reason"] == "invalid_output" and not response["applied"]
    assert [call["validation_errors"] for call in diagnostics["model_calls"]] == [expected, expected]
    assert "问题标记不应出现在调用记录" not in json.dumps(stored.model_calls, ensure_ascii=False)


def test_latency_report_hourly_percentiles_exclude_missing_first_token(db_session):
    client, _ = provider()
    _, template = virtual_run(turn(db_session, client, max_seconds=0))
    run = db_session.get(WorkflowRun, template.run_id)
    model_calls = [
        {"started_at": "2026-11-18T18:00:00+08:00", "first_token_ms": 100, "latency_ms": 200, "status": "ok", "retry": False},
        {"started_at": "2026-11-18T10:17:00Z", "first_token_ms": 200, "latency_ms": 300, "status": "stall_timeout", "retry": True},
        {"started_at": "2026-11-18T10:59:59Z", "first_token_ms": None, "latency_ms": 8000, "status": "first_token_timeout", "retry": False},
        {"started_at": "2026-11-18T11:00:00Z", "first_token_ms": None, "latency_ms": 40000, "status": "budget_cut", "retry": False},
    ]
    for calls in (None, model_calls):
        message = Message(conversation_id=run.conversation_id, role="user", channel="text", content="测试")
        db_session.add(message)
        db_session.flush()
        db_session.add(AgentTurn(run_id=run.run_id, message_id=message.message_id, stage=template.stage,
                                 allowed_tools=[], context_digest={}, tool_calls=[], result={}, applied={}, rejected=[],
                                 stop_reason="final", model_name="mock", latency_ms=0, usage={}, model_calls=calls))
    db_session.flush()
    first, second = hourly_latency(db_session.connection())
    assert first == {"hour_utc": "2026-11-18T10:00:00Z", "calls": 3, "timeouts": 2, "retries": 1, "budget_cuts": 0,
                     "output_caps": 0,
                     "first_token_ms": {"p50": 150, "p90": 190, "p95": 195, "p99": 199},
                     "total_ms": {"p50": 300, "p90": 6460, "p95": pytest.approx(7230), "p99": pytest.approx(7846)}}
    assert second["hour_utc"] == "2026-11-18T11:00:00Z" and second["first_token_ms"] is None
    assert second["calls"] == second["budget_cuts"] == 1 and second["timeouts"] == 0


@pytest.mark.parametrize(("raw", "expected"), [(None, 8), ("20", 20.0), ("90", 30), ("0", 1), ("快", 8)])
def test_first_token_timeout_is_configurable_but_bounded(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("TOURISM_LLM_FIRST_TOKEN_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("TOURISM_LLM_FIRST_TOKEN_TIMEOUT", raw)
    assert OpenAICompatibleClient(base_url="http://x", api_key="first-token-timeout-test-key", model="m").first_token_timeout == expected


def test_retry_after_tools_is_opt_in(db_session, planning_catalog, monkeypatch):
    monkeypatch.setenv("TOURISM_LLM_RETRY_AFTER_TOOLS", "on")
    client, calls = provider(tool_stream(), text_stream(delay=9), text_stream())
    response, stored = virtual_run(turn(db_session, client))
    assert len(calls) == 3 and [row["retry"] for row in stored.model_calls] == [False, False, True]
    assert [row["status"] for row in stored.model_calls][:2] == ["ok", "first_token_timeout"]


def test_turn_budget_env_override(monkeypatch):
    from bianliang.assistant.client import TURN_BUDGET_SECONDS, turn_budget

    monkeypatch.delenv("TOURISM_LLM_TURN_BUDGET", raising=False)
    assert turn_budget() == TURN_BUDGET_SECONDS == 40
    monkeypatch.setenv("TOURISM_LLM_TURN_BUDGET", "60")
    assert turn_budget() == 60
    monkeypatch.setenv("TOURISM_LLM_TURN_BUDGET", "500")
    assert turn_budget() == 90
    monkeypatch.setenv("TOURISM_LLM_TURN_BUDGET", "abc")
    assert turn_budget() == 40
