import ast
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from bianliang.assistant.client import ModelError, ModelReply, OpenAICompatibleClient, ScriptedModelClient, ToolCall
from bianliang.assistant.loop import query_loop
from bianliang.assistant.tools import result


def loop(script, execute=None, versions=None, **budget):
    async def default(name, args):
        return result(data={"found": args})
    return asyncio.run(query_loop(ScriptedModelClient(script), [], [], execute or default,
                                  versions or (lambda: {}), {}, **budget))


def call(**args):
    return ModelReply(tool_calls=[ToolCall("catalog_search", args)])


def test_duplicate_call_stops_with_existing_results():
    outcome = loop([call(q="园"), call(q="园")])
    assert outcome.stop_reason == "no_progress" and len(outcome.tool_calls) == 1
    assert outcome.result.requirement_changes == []
    assert outcome.model_calls[1]["tool_calls"][0]["status"] == "no_progress"


@pytest.mark.parametrize("empty,count", [(True, 3), (False, 4)])
def test_no_new_evidence_stops(empty, count):
    async def same(name, args):
        return result("empty" if empty else "ok", data=None if empty else {"same": True})
    outcome = loop([call(q=str(i)) for i in range(5)], execute=same)
    assert outcome.stop_reason == "no_progress" and len(outcome.tool_calls) == count


def test_tool_budget_records_completed_queries():
    outcome = loop([call(q=str(i)) for i in range(10)], max_tool_calls=8)
    assert outcome.stop_reason == "tool_budget" and len(outcome.tool_calls) == 8


def test_model_retries_once_and_records_usage():
    assert loop([ModelError("unavailable"), {}]).stop_reason == "final"
    assert loop([ModelError("one"), ModelError("two")]).stop_reason == "model_error"
    assert loop([ModelReply(final={}, usage={"total_tokens": 7})]).usage == {"total_tokens": 7}


def test_invalid_result_repair_and_item_tolerance():
    assert loop(["no json", "still no json"]).stop_reason == "invalid_output"
    outcome = loop(["bad", {"intents": [{"kind": "other"}, {"kind": "smalltalk"}], "requirement_changes": [None]}])
    assert outcome.stop_reason == "final" and len(outcome.result.intents) == 1 and len(outcome.rejected) == 2


def test_time_limit_cancels_model_and_tool():
    cancelled = []
    async def slow(messages, tools):
        try:
            await asyncio.sleep(1)
        finally:
            cancelled.append(True)
    assert loop([slow], max_seconds=0.01).stop_reason == "time_budget"
    assert cancelled == [True]
    async def slow_tool(name, args):
        await asyncio.sleep(1)
    assert loop([call(q="x")], execute=slow_tool, max_seconds=0.01).stop_reason == "time_budget"


def test_versions_checked_before_and_after_every_tool():
    state = {}
    async def mutate(name, args):
        state["revision"] = 1
        return result(data={"facts": 1})
    assert loop([call(q="x"), {}], execute=mutate, versions=lambda: dict(state)).stop_reason == "version_changed"
    assert loop([{}], versions=lambda: {"revision": 2}).stop_reason == "version_changed"


def test_parallel_read_calls_overlap():
    started, gate = set(), asyncio.Event()
    async def execute(name, args):
        started.add(args["q"])
        if len(started) == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 0.5)
        return result(data=args)
    outcome = loop([ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "a"}), ToolCall("catalog_search", {"q": "b"})]), {}], execute=execute)
    assert outcome.stop_reason == "final" and len(outcome.tool_calls) == 2


def test_agent_import_graph_contains_no_write_services():
    root = Path(__file__).resolve().parents[1]
    pending, visited = ["bianliang.assistant.agent"], set()
    forbidden = ("bianliang.workflow", "bianliang.workspace", "bianliang.requirements", "bianliang.expenses", "bianliang.jobs", "bianliang.itinerary")
    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        assert not module.startswith(forbidden), module
        path = root.joinpath(*module.split(".")).with_suffix(".py")
        if path.is_file():
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("bianliang."):
                    pending.append(node.module)
                if isinstance(node, ast.Import):
                    pending.extend(a.name for a in node.names if a.name.startswith("bianliang."))


def test_openai_tools_roundtrip_and_safe_error(caplog):
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer mock-private-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "abc", "function": {"name": "catalog_search", "arguments": '{"q":"园"}'}}]}}], "usage": {"total_tokens": 5}})
    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key="mock-private-key", model="mock", transport=httpx.MockTransport(respond))
    reply = asyncio.run(client.complete([{"role": "user", "content": "prompt-private"}], [{"type": "function"}]))
    assert reply.tool_calls[0].arguments == {"q": "园"} and reply.usage["total_tokens"] == 5
    assert received[0]["tool_choice"] == "auto"
    client.transport = httpx.MockTransport(lambda request: httpx.Response(401, text="mock-private-key prompt-private"))
    with pytest.raises(ModelError) as error:
        asyncio.run(client.complete([], []))
    assert "mock-private-key" not in str(error.value) + caplog.text
    assert "prompt-private" not in str(error.value) + caplog.text


def test_large_parallel_batch_runs_only_budgeted_prefix():
    outcome = loop([ModelReply(tool_calls=[ToolCall("catalog_search", {"q": str(i)}) for i in range(10)])])
    assert outcome.stop_reason == "tool_budget" and len(outcome.tool_calls) == 8


def test_duplicate_in_batch_and_ignored_trip_arguments():
    outcome = loop([ModelReply(tool_calls=[ToolCall("trip_state", {"trip_id": "a"}), ToolCall("trip_state", {"trip_id": "b"})])])
    assert outcome.stop_reason == "no_progress" and len(outcome.tool_calls) == 1


def test_tool_exception_returns_safe_unavailable_result():
    async def broken(name, args):
        raise RuntimeError("private upstream payload")
    outcome = loop([call(q="x"), {}], execute=broken)
    assert outcome.stop_reason == "final" and outcome.tool_calls[0]["status"] == "unavailable"
    assert "private" not in str(outcome.tool_calls)


def test_parallel_timeout_retains_already_completed_evidence():
    async def execute(name, args):
        if args["q"] == "slow":
            await asyncio.sleep(1)
        return result(data=args)
    outcome = loop([ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "fast"}), ToolCall("catalog_search", {"q": "slow"})])], execute=execute, max_seconds=0.01)
    assert outcome.stop_reason == "time_budget" and len(outcome.tool_calls) == 1
    assert outcome.tool_calls[0]["result"]["data"] == {"q": "fast"}
    assert [row["status"] for row in outcome.model_calls[0]["tool_calls"]] == ["ok", "timeout"]


@pytest.mark.parametrize("model,expected", [
    ("qwen3.7-plus", {"enable_thinking": False}), ("Qwen3-32B", {"enable_thinking": False}),
    ("kimi-k2.6", {"thinking": {"type": "disabled"}}), ("other-model", {}),
])
@pytest.mark.parametrize("thinking", ["off", "on"])
def test_thinking_payload(monkeypatch, model, expected, thinking):
    monkeypatch.setenv("TOURISM_LLM_THINKING", thinking)
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key="mock-key", model=model,
                                    transport=httpx.MockTransport(respond))
    asyncio.run(client.complete([], []))
    assert {key: received[0][key] for key in ("enable_thinking", "thinking") if key in received[0]} == (expected if thinking == "off" else {})
    assert "response_format" not in received[0]


def test_thinking_defaults_off(monkeypatch):
    monkeypatch.delenv("TOURISM_LLM_THINKING", raising=False)
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key="mock-key", model="qwen3.7-plus",
                                    transport=httpx.MockTransport(respond))
    asyncio.run(client.complete([], []))
    assert received[0]["enable_thinking"] is False


def test_json_mode_only_in_final_repair_request():
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        content = "not json" if len(received) == 1 else '{"planning_request":false}'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                       "usage": {"total_tokens": 7, "completion_tokens_details": {"reasoning_tokens": 2}}})
    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key="mock-key", model="qwen3.7-plus",
                                    transport=httpx.MockTransport(respond))
    outcome = asyncio.run(query_loop(client, [], [{"type": "function"}], None, lambda: {}, {}))
    assert outcome.stop_reason == "final" and len(received) == 2
    assert "tools" in received[0] and "response_format" not in received[0]
    assert "tools" not in received[1] and "tool_choice" not in received[1]
    assert received[1]["response_format"] == {"type": "json_object"}
    assert outcome.usage["total_tokens"] == 14
    assert [call["raw_final_output"] for call in outcome.model_calls] == ["not json", '{"planning_request":false}']
    assert all(call["latency_ms"] >= 0 and call["usage"]["completion_tokens_details"]["reasoning_tokens"] == 2 for call in outcome.model_calls)


def test_json_mode_suppressed_with_tools():
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    client = OpenAICompatibleClient(base_url="https://model.invalid/v1", api_key="mock-key", model="qwen3.7-plus",
                                    transport=httpx.MockTransport(respond))
    asyncio.run(client.complete([], [{"type": "function"}], json_object=True))
    assert "response_format" not in received[0]


def test_repair_cannot_execute_tools():
    outcome = loop(["bad", call(q="forbidden repair")])
    assert outcome.stop_reason == "invalid_output" and outcome.tool_calls == []


def test_model_diagnostics_include_errors_and_timeouts():
    outcome = loop([ModelError("private error"), {}])
    assert [call["status"] for call in outcome.model_calls] == ["model_error", "ok"]
    assert "private error" not in str(outcome.model_calls)
    async def slow(messages, tools):
        await asyncio.sleep(1)
    outcome = loop([slow], max_seconds=0.01)
    assert outcome.model_calls[0]["status"] == "timeout" and outcome.model_calls[0]["usage"] == {}
    assert outcome.model_calls[0]["latency_ms"] >= 0


@pytest.mark.parametrize("seconds,first_elapsed,expected_timeouts,stop", [
    (40, 20, [20, 20], "final"), (35, 20, [20, 15], "final"),
    (34, 20, [20], "model_error"), (20, 20, [20], "time_budget"), (8, 8, [8], "time_budget"),
])
def test_single_call_timeout_and_retry_threshold(monkeypatch, seconds, first_elapsed, expected_timeouts, stop):
    now, timeouts = [0], []

    async def fake_wait_for(request, *, timeout):
        timeouts.append(timeout)
        return await request

    async def timeout_once(messages, tools):
        now[0] += first_elapsed
        raise TimeoutError()

    monkeypatch.setattr("bianliang.assistant.loop.asyncio.wait_for", fake_wait_for)
    client = ScriptedModelClient([timeout_once, {}])
    messages, tools = [{"role": "user", "content": "测试"}], [{"type": "function"}]
    outcome = asyncio.run(query_loop(client, messages, tools, None, lambda: {}, {}, max_seconds=seconds, clock=lambda: now[0]))
    assert outcome.stop_reason == stop and timeouts == expected_timeouts
    assert [row["retry"] for row in outcome.model_calls] == ([False, True] if len(timeouts) == 2 else [False])
    assert [row["timeout_seconds"] for row in outcome.model_calls] == expected_timeouts
    if len(timeouts) == 2:
        assert client.calls[0] == client.calls[1]


def test_second_timeout_stops_even_with_time_remaining(monkeypatch):
    now = [0]

    async def fake_wait_for(request, *, timeout):
        assert timeout == 20
        return await request

    async def timeout(messages, tools):
        now[0] += 20
        raise TimeoutError()

    monkeypatch.setattr("bianliang.assistant.loop.asyncio.wait_for", fake_wait_for)
    client = ScriptedModelClient([timeout, timeout, {}])
    outcome = asyncio.run(query_loop(client, [], [], None, lambda: {}, {}, max_seconds=65, clock=lambda: now[0]))
    assert outcome.stop_reason == "model_error" and now[0] == 40
    assert len(client.calls) == 2 and [row["retry"] for row in outcome.model_calls] == [False, True]


def test_retry_marker_resets_after_successful_query(monkeypatch):
    now = [0]

    async def fake_wait_for(request, *, timeout):
        return await request

    async def timeout(messages, tools):
        now[0] += 20
        raise TimeoutError()

    async def execute(name, args):
        return result(data={"found": True})

    monkeypatch.setattr("bianliang.assistant.loop.asyncio.wait_for", fake_wait_for)
    client = ScriptedModelClient([timeout, call(q="x"), timeout, {}])
    outcome = asyncio.run(query_loop(client, [], [], execute, lambda: {}, {}, max_seconds=80, clock=lambda: now[0]))
    assert outcome.stop_reason == "final"
    assert [row["retry"] for row in outcome.model_calls] == [False, True, False, True]
