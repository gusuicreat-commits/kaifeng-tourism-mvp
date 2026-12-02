import ast
import asyncio
import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from bianliang.assistant.client import ModelError, ModelReply, OpenAICompatibleClient, ScriptedModelClient, ToolCall
from bianliang.assistant.loop import query_loop
from bianliang.assistant.tools import result
from bianliang.workflow.grounding import grounded_items
from bianliang.workflow.service import audit_calls


def loop(script, execute=None, versions=None, **budget):
    async def default(name, args):
        return result(data={"found": args})
    return asyncio.run(query_loop(ScriptedModelClient(script), [], [], execute or default,
                                  versions or (lambda: {}), {}, **budget))


def call(**args):
    return ModelReply(tool_calls=[ToolCall("catalog_search", args)])


def test_tool_message_is_compact_but_grounding_and_audit_keep_full_result():
    metadata = dict.fromkeys(("revision", "verification_method", "verified_at", "reviewer", "rights_status",
                              "effective_from", "effective_to", "observed_at", "unresolved_refs", "legacy_kind",
                              "legacy_id", "created_at", "updated_at", "coordinate_system", "external_poi_id",
                              "superseded_by", "result_digest"), "metadata")
    source = {"source_id": "source1", "name": "reference", "rights_status": "internal_only"}
    program = {"item_id": "program:show", "program_id": "show", "place_id": "stage", "title": "show",
               "starts": ["19:30"], "ends_known": False, "starts_at": "19:30", "ends_at": None}
    opening = {"rule_id": "opening1", "closed": False, "reentry": "unknown", "basis": "reference"}
    full = result(data={"item_type": "place", "item_id": "place:park", "place_id": "park", "date": "2026-12-01", **metadata,
        "programs": [{**program, **metadata, "sources": [source], "status": {
            "validation_status": "unverified", "business_status": "active", "planning_status": "reference"}}],
        "opening": [{**opening, "status": {"validation_status": None, "rights_status": "internal_only"}}],
        "media": [{"media_id": "image1", "item_id": "program:media_reference"}],
        "free_time_suggestions": [], "period_counts": {"evening": 1}, "total_sessions": 1, "truncated": False},
        sources=[source], scope={"date": "2026-12-01"})
    original = deepcopy(full)

    async def execute(name, arguments):
        return full

    def answer(messages, tools):
        message = json.loads(messages[-1]["content"])
        assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "detail"
        assert message == {**full, "sources": [{"source_id": "source1", "name": "reference"}], "data": {
            "item_type": "place", "item_id": "place:park", "place_id": "park", "date": "2026-12-01",
            "program_count": 1, "programs_hint": "当天节目与场次请用 sessions_on_date 按地点查询",
            "opening": [opening], "media_count": 1, "free_time_suggestions": [],
            "period_counts": {"evening": 1}, "total_sessions": 1, "truncated": False}}
        return {"intents": [{"kind": "question"}],
                "answer": {"text": "资料显示当天开放。", "basis": "tools", "evidence": [0]}}

    query = ModelReply(tool_calls=[ToolCall("catalog_detail", {"item_id": "place:park", "date": "2026-12-01"}, "detail")])
    outcome = loop([query, answer], execute=execute)
    assert outcome.stop_reason == "final" and outcome.result.answer.evidence == [0]
    assert outcome.tool_calls[0]["result"] == outcome.audited_tool_calls[0]["result"] == full == original
    assert audit_calls(outcome.audited_tool_calls)[0]["result"] == original
    assert grounded_items({}, outcome.tool_calls) == {"place:park", "program:show", "program:media_reference"}


@pytest.mark.parametrize("name, arguments, data, expected", [
    ("catalog_detail", {"item_id": "program:show", "date": "2026-12-01"},
     {"item_type": "program", "item_id": "program:show", "revision": 1,
      "sessions": {"items": [{"starts_at": "19:30", "ends_at": None, "revision": 2}]}},
     {"item_type": "program", "item_id": "program:show", "sessions": {"items": [{"starts_at": "19:30"}]}}),
    ("sessions_on_date", {"item_id": "place:park", "date": "2026-12-01", "window_start": "18:00"},
     {"item_id": "place:park", "items": [{"item_id": "program:show", "title": "show", "starts": ["19:30"],
                                        "ends_known": False}], "total_sessions": 1, "truncated": False},
     {"item_id": "place:park", "items": [{"item_id": "program:show", "title": "show", "starts": ["19:30"],
                                        "ends_known": False}], "total_sessions": 1, "truncated": False}),
    ("catalog_search", {"q": "park"},
     {"items": [{"item_type": "place", "item_id": "place:park", "title": "park", "sources": [], "revision": 2}]},
     {"items": [{"item_type": "place", "item_id": "place:park", "title": "park"}]}),
])
def test_other_tool_messages_keep_the_existing_model_view(name, arguments, data, expected):
    full = result(data=data)

    async def execute(tool_name, tool_arguments):
        assert (tool_name, tool_arguments) == (name, arguments)
        return full

    def answer(messages, tools):
        assert json.loads(messages[-1]["content"]) == {**full, "data": expected}
        return {"intents": [{"kind": "question"}],
                "answer": {"text": "查询有结果。", "basis": "tools", "evidence": [0]}}

    outcome = loop([ModelReply(tool_calls=[ToolCall(name, arguments)]), answer], execute=execute)
    assert outcome.stop_reason == "final"


def test_first_duplicate_references_the_original_tool_message_and_allows_a_final_answer():
    query = ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "园"}, "original")])
    duplicate = ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "园"}, "repeat")])

    def answer(messages, tools):
        original, reminder = messages[1], messages[-1]
        assert original["tool_call_id"] == "original"
        assert json.loads(original["content"])["data"] == {"found": {"q": "园"}}
        assert messages[-2]["role"] == "assistant" and messages[-2]["tool_calls"][0]["id"] == "repeat"
        assert reminder["role"] == "tool" and reminder["tool_call_id"] == "repeat"
        receipt = json.loads(reminder["content"])
        assert receipt["status"] == "duplicate_reminded" and receipt["previous_tool_call_id"] == "original"
        assert "请直接依据已有工具结果给出最终答复" in receipt["message"] and "data" not in receipt
        return {"intents": [{"kind": "question"}], "answer": {"text": "查询有结果。", "basis": "tools", "evidence": [0]}}

    outcome = loop([query, duplicate, answer])
    assert outcome.stop_reason == "final" and outcome.result.answer.text == "查询有结果。"
    assert [row["status"] for row in outcome.audited_tool_calls] == ["ok", "duplicate_reminded"]
    assert len(outcome.tool_calls) == 1


@pytest.mark.parametrize("second_key", ["园", "塔"])
def test_second_duplicate_call_stops_with_existing_results(second_key):
    outcome = loop([call(q="园"), call(q="塔"), call(q="园"), call(q=second_key)])
    assert outcome.stop_reason == "no_progress" and len(outcome.tool_calls) == 2
    assert outcome.result.requirement_changes == []
    assert outcome.model_calls[2]["tool_calls"][0]["status"] == "duplicate_reminded"
    assert outcome.model_calls[3]["tool_calls"][0]["status"] == "no_progress"


@pytest.mark.parametrize("empty,count", [(True, 3), (False, 4)])
def test_no_new_evidence_stops(empty, count):
    async def same(name, args):
        return result("empty" if empty else "ok", data=None if empty else {"same": True})
    outcome = loop([call(q=str(i)) for i in range(5)], execute=same)
    assert outcome.stop_reason == "no_progress" and len(outcome.tool_calls) == count


def test_duplicate_reminder_does_not_advance_or_reset_stagnation():
    async def empty(name, args):
        return result("empty")

    outcome = loop([call(q="first"), call(q="second"), call(q="first"), call(q="third"), {}], execute=empty)
    # 第三次查空即判定无进展，随后给一次不带工具的收尾，模型据已有结果作答。
    assert len(outcome.tool_calls) == 3 and outcome.corrections[-1]["finalize"] == "no_progress"
    finalize = outcome.model_calls[4]
    assert (finalize["purpose"], finalize["tools_enabled"], finalize["repair"]) == ("finalize", False, False)
    assert outcome.stop_reason == "final" and len(outcome.model_calls) == 5


def test_tool_budget_records_completed_queries():
    outcome = loop([call(q=str(i)) for i in range(10)], max_tool_calls=8)
    assert outcome.stop_reason == "tool_budget" and len(outcome.tool_calls) == 8


@pytest.mark.parametrize(("limit", "tail", "statuses", "stop", "calls", "finalized"), [
    (1, {}, ["ok"], "final", 3, True),
    (2, call(q="塔"), ["ok", "duplicate_reminded"], "final", 4, True),
    (2, "invalid JSON", ["ok", "duplicate_reminded"], "tool_budget", 3, False),
])
def test_duplicate_reminder_shares_tool_and_correction_budget(limit, tail, statuses, stop, calls, finalized):
    # 查询次数用完后给一次收尾；格式修复仍占同一预算，用完就停。
    outcome = loop([call(q="园"), call(q="园"), tail, {}], max_tool_calls=limit)
    assert outcome.stop_reason == stop and len(outcome.model_calls) == calls
    assert [row["status"] for row in outcome.audited_tool_calls] == statuses
    assert len(outcome.tool_calls) == 1
    assert outcome.corrections == ([{"finalize": "tool_budget", "after_model_call": calls - 2}] if finalized else [])


def test_finalize_answers_from_existing_results_without_tools():
    async def empty(name, args):
        return result("empty")
    seen = []

    def answer(messages, tools):
        seen.append((tools, messages[-1]))
        return {"intents": [{"kind": "question"}], "answer": {"text": "资料里暂时没有。", "basis": "none", "evidence": []}}

    outcome = loop([call(q="a"), call(q="b"), call(q="c"), answer], execute=empty)
    assert outcome.stop_reason == "final" and outcome.result.answer.text == "资料里暂时没有。"
    tools, last = seen[0]
    assert tools == [] and last["role"] == "system" and "不能再调用工具" in last["content"]


@pytest.mark.parametrize("tail,stop", [(call(q="d"), "no_progress"), (ModelError("down"), "no_progress"),
                                       ("invalid JSON", "no_progress")])
def test_failed_finalize_falls_back_to_original_stop(tail, stop):
    async def empty(name, args):
        return result("empty")
    outcome = loop([call(q="a"), call(q="b"), call(q="c"), tail], execute=empty)
    assert outcome.stop_reason == stop and len(outcome.model_calls) == 4 and len(outcome.tool_calls) == 3


def test_model_retries_once_and_records_usage():
    assert loop([ModelError("unavailable", unresponsive=True), {}]).stop_reason == "final"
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
    executed = []

    async def execute(name, args):
        executed.append((name, args))
        return result(data=args)

    def answer(messages, tools):
        assistant, original, reminder, fresh = messages
        assert [row["id"] for row in assistant["tool_calls"]] == [
            row["tool_call_id"] for row in (original, reminder, fresh)] == ["call_0", "call_1", "call_2"]
        assert json.loads(reminder["content"])["previous_tool_call_id"] == "call_0"
        assert json.loads(fresh["content"])["data"] == {"q": "塔"}
        return {}

    outcome = loop([ModelReply(tool_calls=[ToolCall("trip_state", {"trip_id": "a"}),
                                          ToolCall("trip_state", {"trip_id": "b"}),
                                          ToolCall("catalog_search", {"q": "塔"})]), answer], execute=execute)
    assert outcome.stop_reason == "final"
    assert executed == [("trip_state", {"trip_id": "a"}), ("catalog_search", {"q": "塔"})]
    assert [row["status"] for row in outcome.audited_tool_calls] == ["ok", "duplicate_reminded", "ok"]
    assert [row["name"] for row in outcome.tool_calls] == ["trip_state", "catalog_search"]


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
    outcome = loop([ModelError("private error", unresponsive=True), {}])
    assert [call["status"] for call in outcome.model_calls] == ["model_error", "ok"]
    assert "private error" not in str(outcome.model_calls)
    async def slow(messages, tools):
        await asyncio.sleep(1)
    outcome = loop([slow], max_seconds=0.01)
    assert outcome.model_calls[0]["status"] == "budget_cut" and outcome.model_calls[0]["usage"] == {}
    assert outcome.model_calls[0]["latency_ms"] >= 0


@pytest.mark.parametrize("seconds,first_elapsed,expected_timeouts,stop", [
    (40, 8, [40, 32], "final"), (20, 8, [20, 12], "final"),
    (19, 8, [19], "model_unresponsive"), (8, 8, [8], "time_budget"),
])
def test_single_call_timeout_and_retry_threshold(seconds, first_elapsed, expected_timeouts, stop):
    now = [0]

    async def timeout_once(messages, tools):
        now[0] += first_elapsed
        raise TimeoutError()

    client = ScriptedModelClient([timeout_once, {}])
    messages, tools = [{"role": "user", "content": "测试"}], [{"type": "function"}]
    outcome = asyncio.run(query_loop(client, messages, tools, None, lambda: {}, {}, max_seconds=seconds, clock=lambda: now[0]))
    assert outcome.stop_reason == stop
    assert [row["retry"] for row in outcome.model_calls] == ([False, True] if len(expected_timeouts) == 2 else [False])
    assert [row["timeout_seconds"] for row in outcome.model_calls] == expected_timeouts
    if len(expected_timeouts) == 2:
        assert client.calls[0] == client.calls[1]


def test_second_timeout_stops_even_with_time_remaining():
    now = [0]

    async def timeout(messages, tools):
        now[0] += 8
        raise TimeoutError()

    client = ScriptedModelClient([timeout, timeout, {}])
    outcome = asyncio.run(query_loop(client, [], [], None, lambda: {}, {}, max_seconds=65, clock=lambda: now[0]))
    assert outcome.stop_reason == "model_unresponsive" and now[0] == 16
    assert len(client.calls) == 2 and [row["retry"] for row in outcome.model_calls] == [False, True]


def test_remaining_budget_rechecked_after_retry_version_lookup():
    now = [0]

    async def timeout(messages, tools):
        now[0] += 8
        raise TimeoutError()

    client = ScriptedModelClient([timeout, {}])

    def versions():
        if client.calls:
            now[0] += 1
        return {}

    outcome = asyncio.run(query_loop(client, [], [], None, versions, {}, max_seconds=20, clock=lambda: now[0]))
    assert outcome.stop_reason == "model_unresponsive" and len(client.calls) == 1


def test_retry_marker_resets_after_successful_query():
    now = [0]

    async def timeout(messages, tools):
        now[0] += 8
        raise TimeoutError()

    async def execute(name, args):
        return result(data={"found": True})

    client = ScriptedModelClient([timeout, call(q="x"), timeout, {}])
    outcome = asyncio.run(query_loop(client, [], [], execute, lambda: {}, {}, max_seconds=80, clock=lambda: now[0]))
    assert outcome.stop_reason == "model_unresponsive"
    assert [row["retry"] for row in outcome.model_calls] == [False, True, False]
