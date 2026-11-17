import asyncio
from dataclasses import dataclass, field
import json
import time

from bianliang.assistant.client import ModelError
from bianliang.assistant.contract import AgentResult, parse_result


@dataclass
class LoopOutcome:
    result: AgentResult = field(default_factory=AgentResult)
    raw_result: dict = field(default_factory=dict)
    rejected: list[dict] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    model_calls: list[dict] = field(default_factory=list)
    corrections: list[dict] = field(default_factory=list)
    raw_final_output: object = None
    stop_reason: str = "final"
    usage: dict = field(default_factory=dict)
    latency_ms: int = 0


async def query_loop(client, messages, tools, execute, versions, expected_versions, *,
                     max_tool_calls=8, max_seconds=40, clock=time.monotonic, prevalidate=None):
    start, outcome = clock(), LoopOutcome()
    seen_calls, seen_data, stagnant, repairs, failures = set(), set(), 0, 0, 0
    query_nudged, prevalidated, correction_cost = False, False, 0
    request_marker = {}
    format_mode = False

    def changed():
        return versions() != expected_versions

    def stop(reason):
        outcome.stop_reason = reason
        outcome.latency_ms = max(0, int((clock() - start) * 1000))
        return outcome

    def correct(content, marker):
        nonlocal correction_cost, request_marker
        if len(outcome.tool_calls) + correction_cost >= max_tool_calls:
            return False
        correction_cost += 1
        outcome.corrections.append({**marker, "after_model_call": len(outcome.model_calls) - 1})
        messages.append({"role": "assistant", "content": reply.final if isinstance(reply.final, str)
                         else json.dumps(reply.final, ensure_ascii=False)})
        messages.append({"role": "system", "content": content})
        request_marker = marker
        return True

    while True:
        remaining = max_seconds - (clock() - start)
        if remaining <= 0:
            return stop("time_budget")
        if changed():
            return stop("version_changed")
        tick = clock()
        timeout = min(remaining, 20)
        model_record = {"index": len(outcome.model_calls), "repair": "format" if format_mode else False,
                        "tools_enabled": bool(tools) and not format_mode, **request_marker,
                        "retry": bool(failures), "timeout_seconds": timeout,
                        "usage": {}, "raw_final_output": None, "tool_calls": []}
        try:
            request = client.complete(messages, [], json_object=True) if format_mode else client.complete(messages, tools)
            reply = await asyncio.wait_for(request, timeout=timeout)
        except (ModelError, TimeoutError) as error:
            model_record.update(status="timeout" if isinstance(error, TimeoutError) else "model_error",
                                latency_ms=max(0, int((clock() - tick) * 1000)))
            outcome.model_calls.append(model_record)
            remaining = max_seconds - (clock() - start)
            if remaining <= 0:
                return stop("time_budget")
            failures += 1
            if failures > 1 or (isinstance(error, TimeoutError) and remaining < 15):
                return stop("model_error")
            continue
        failures = 0
        request_marker = {}
        model_record.update(status="ok", latency_ms=max(0, int((clock() - tick) * 1000)),
                            usage=reply.usage, raw_final_output=reply.final,
                            tool_calls=[{"name": call.name, "arguments": call.arguments, "status": "not_executed"}
                                        for call in reply.tool_calls])
        outcome.model_calls.append(model_record)
        if not reply.tool_calls:
            outcome.raw_final_output = reply.final
        for key, value in reply.usage.items():
            if isinstance(value, (int, float)):
                outcome.usage[key] = outcome.usage.get(key, 0) + value
        if clock() - start >= max_seconds:
            return stop("time_budget")
        if changed():
            return stop("version_changed")
        if format_mode and reply.tool_calls:
            for trace in model_record["tool_calls"]:
                trace["status"] = "invalid_output"
            return stop("invalid_output")
        if not reply.tool_calls:
            try:
                outcome.result, outcome.rejected, outcome.raw_result = parse_result(reply.final)
            except (ValueError, TypeError):
                repairs += 1
                if repairs > 1:
                    return stop("invalid_output")
                format_mode = True
                if not correct("输出不符合 AgentResult 契约，请修复为一个 JSON 对象，不调用工具。", {"repair": "format"}):
                    return stop("tool_budget")
                continue
            format_mode = False
            if (not query_nudged and not outcome.tool_calls and outcome.result.answer is not None
                    and outcome.result.answer.basis == "none"
                    and any(intent.kind == "question" for intent in outcome.result.intents)):
                query_nudged = True
                if not correct("你本轮没有调用任何查询工具。若用户在问开放时间、场次、价格、位置等事实，必须先调用工具；若确实不涉及事实，请原样再次输出结果。",
                               {"nudge": "query_first"}):
                    return stop("tool_budget")
                continue
            issues = prevalidate(outcome) if prevalidate is not None else []
            if clock() - start >= max_seconds:
                return stop("time_budget")
            if changed():
                return stop("version_changed")
            if issues and not prevalidated:
                prevalidated = True
                grounding_hint = "请先用 catalog_search 查到该对象的真实 ID。" if any(
                    row.get("reason") == "item_not_grounded" for row in issues) else ""
                if not correct("结果预校验未通过，请依据本轮上下文和工具回执修正一次，保留其他有效内容。"
                               + grounding_hint + "问题清单："
                               + json.dumps(issues, ensure_ascii=False), {"repair": "prevalidate"}):
                    return stop("tool_budget")
                continue
            return stop("final")
        batch, pending_stop = [], None
        for call in reply.tool_calls:
            args = {key: value for key, value in call.arguments.items() if key != "trip_id"} if isinstance(call.arguments, dict) else call.arguments
            key = json.dumps([call.name, args], sort_keys=True, default=str)
            if key in seen_calls:
                pending_stop = "no_progress"
                break
            if len(outcome.tool_calls) + len(batch) + correction_cost >= max_tool_calls:
                pending_stop = "tool_budget"
                break
            seen_calls.add(key)
            batch.append(call)
        if pending_stop:
            for trace in model_record["tool_calls"][len(batch):]:
                trace["status"] = pending_stop
        if not batch:
            return stop(pending_stop)
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": call.call_id or f"call_{len(outcome.tool_calls) + i}", "type": "function",
             "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)}}
            for i, call in enumerate(batch)]})

        async def invoke(call):
            tick = clock()
            if changed():
                return None
            try:
                result = await execute(call.name, call.arguments)
            except Exception:
                result = {"status": "unavailable", "data": None, "sources": [], "as_of": None,
                          "scope": {}, "gaps": [{"reason": "tool_failed"}], "error": {"code": "tool_failed"}}
            return {"name": call.name, "arguments": call.arguments, "status": result["status"],
                    "result": result, "latency_ms": max(0, int((clock() - tick) * 1000))}

        records, timed_out = [None] * len(batch), False

        async def collect(index, call):
            records[index] = await invoke(call)
            trace = model_record["tool_calls"][index]
            trace["status"] = records[index]["status"] if records[index] else "version_changed"
            if records[index]:
                trace["latency_ms"] = records[index]["latency_ms"]

        try:
            await asyncio.wait_for(asyncio.gather(*(collect(i, call) for i, call in enumerate(batch))),
                                             timeout=max(0.001, max_seconds - (clock() - start)))
        except TimeoutError:
            timed_out = True
            for trace in model_record["tool_calls"][:len(batch)]:
                if trace["status"] == "not_executed":
                    trace["status"] = "timeout"
        batch_stop = None
        for call, record in zip(batch, records):
            if record is None:
                if timed_out:
                    continue
                batch_stop = "version_changed"
                continue
            index = len(outcome.tool_calls)
            outcome.tool_calls.append(record)
            messages.append({"role": "tool", "tool_call_id": call.call_id or f"call_{index}",
                             "content": json.dumps(record["result"], ensure_ascii=False, default=str)})
            digest = json.dumps(record["result"].get("data"), sort_keys=True, default=str)
            has_data = record["status"] in ("ok", "partial") and record["result"].get("data") not in (None, {}, [])
            stagnant = stagnant + 1 if not has_data or digest in seen_data else 0
            if has_data:
                seen_data.add(digest)
            if changed():
                batch_stop = "version_changed"
            if stagnant >= 3 and batch_stop is None:
                batch_stop = "no_progress"
        if batch_stop:
            return stop(batch_stop)
        if timed_out:
            return stop("time_budget")
        if pending_stop:
            return stop(pending_stop)
