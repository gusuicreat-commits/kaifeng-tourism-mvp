import asyncio
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import time

from pydantic import ValidationError

from bianliang.assistant.client import (
    MAX_OUTPUT_TOKENS, RETRY_MIN_REMAINING_SECONDS, turn_budget, ModelCallTrace, ModelClient, ModelError,
    output_token_count, redact_model_text, trace_model_call,
)
from bianliang.assistant.contract import AgentResult, parse_result
from bianliang.assistant.model_view import model_result


DUPLICATE_REMINDER = "duplicate_reminded"


@dataclass
class LoopOutcome:
    result: AgentResult = field(default_factory=AgentResult)
    raw_result: dict = field(default_factory=dict)
    rejected: list[dict] = field(default_factory=list)
    audited_tool_calls: list[dict] = field(default_factory=list)
    model_calls: list[dict] = field(default_factory=list)
    corrections: list[dict] = field(default_factory=list)
    normalized: list[dict] = field(default_factory=list)
    raw_final_output: object = None
    stop_reason: str = "final"
    usage: dict = field(default_factory=dict)
    latency_ms: int = 0

    @property
    def tool_calls(self) -> list[dict]:
        return [row for row in self.audited_tool_calls if row["status"] != DUPLICATE_REMINDER]


# 格式修复时提醒保留已经写给游客的内容（常见失误：既要回答又要提问时把回答丢了）。
FORMAT_REPAIR_TEXT = ("输出不符合 AgentResult 契约，请修复为一个 JSON 对象，不调用工具。"
                      "把你刚才这次输出里写给游客的回答放进 answer.text（不要换成聊天记录里更早的回答），"
                      "不要因为同时要提问就丢掉；要问的条件放进 questions。")


# 查询走到头（连续查空、重复查询、查询次数用完）时，不直接放弃，给模型一次不带工具的收尾：
# 依据已经查到的结果作答，没查到的照实说没有。收尾仍走同样的解析与预校验。
FINALIZE_TEXT = ("本轮查询到此为止，不能再调用工具。请只依据上面已有的工具结果输出最终 AgentResult JSON："
                 "查到的照实回答并在 evidence 里引用；没查到的直接说资料里暂时没有，不要编造，也不要换说法再查。"
                 "游客本轮消息里该记的条件和同行情况照常输出。")
TRUNCATED_TEXT = "上一条超过输出长度上限被截断了：answer.text 压缩到 300 字以内，只留要点，再输出完整 JSON。"


def retry_after_tools():
    """默认只在第一次调用、还没查工具时重试（A3）。走不稳定的中转接口时可打开：查过工具后也允许每轮再重试一次。"""
    return os.environ.get("TOURISM_LLM_RETRY_AFTER_TOOLS", "").strip().lower() in ("1", "true", "on")


def validation_errors(error):
    if not isinstance(error, ValidationError):
        return [{"loc": [], "type": "json_invalid"}]
    return [{"loc": list(entry["loc"][:-1] if entry["type"] == "extra_forbidden" else entry["loc"]),
             "type": entry["type"]}
            for entry in error.errors(include_input=False, include_context=False, include_url=False)[:10]]


async def query_loop(client: ModelClient, messages, tools, execute, versions, expected_versions, *,
                     max_tool_calls=8, max_seconds=None, clock=time.monotonic, prevalidate=None,
                     user_text=None):
    max_seconds = turn_budget() if max_seconds is None else max_seconds
    start, outcome = clock(), LoopOutcome()
    seen_calls, seen_data, stagnant, repairs, failures = {}, set(), 0, 0, 0
    retried_after_tools = False
    query_nudged, prevalidated, duplicate_reminded, correction_cost = False, False, False, 0
    request_marker = {}
    format_mode = False
    finalized = None

    def changed():
        return versions() != expected_versions

    def stop(reason):
        outcome.stop_reason = reason
        outcome.latency_ms = max(0, int((clock() - start) * 1000))
        return outcome

    def finalize(reason):
        nonlocal format_mode, finalized, request_marker
        if finalized or changed() or max_seconds - (clock() - start) < RETRY_MIN_REMAINING_SECONDS:
            return False
        finalized = reason
        format_mode = True
        outcome.corrections.append({"finalize": reason, "after_model_call": len(outcome.model_calls) - 1})
        messages.append({"role": "system", "content": FINALIZE_TEXT})
        request_marker = {"finalize": reason}
        return True

    def correct(content, marker):
        nonlocal correction_cost, request_marker
        if len(outcome.audited_tool_calls) + correction_cost >= max_tool_calls:
            return False
        correction_cost += 1
        outcome.corrections.append({**marker, "after_model_call": len(outcome.model_calls) - 1})
        messages.append({"role": "assistant", "content": reply.final if isinstance(reply.final, str)
                         else json.dumps(reply.final, ensure_ascii=False)})
        messages.append({"role": "system", "content": content})
        request_marker = marker
        return True

    while True:
        if clock() - start >= max_seconds:
            return stop("time_budget")
        if changed():
            return stop("version_changed")
        tick = clock()
        remaining = max_seconds - (tick - start)
        if remaining <= 0:
            return stop("time_budget")
        if failures and remaining < RETRY_MIN_REMAINING_SECONDS:
            return stop("model_unresponsive")
        index = len(outcome.model_calls)
        purpose = "retry" if failures else request_marker.get("repair") or request_marker.get("nudge") or (
            "finalize" if "finalize" in request_marker else "normal")
        model_record = {"index": index, "purpose": purpose, "repair": "format" if format_mode and "finalize" not in request_marker else False,
                        "tools_enabled": bool(tools) and not format_mode, **request_marker,
                        "retry": bool(failures), "timeout_seconds": remaining, "tool_calls": [],
                        "start_ms": max(0, int((tick - start) * 1000)),
                        "started_at": datetime.now(UTC).isoformat(), "model_name": client.model_name}
        trace, reply, failure = ModelCallTrace(clock, tick), None, None
        budget = asyncio.timeout(remaining)
        try:
            with trace_model_call(trace):
                async with budget:
                    reply = await client.complete(messages, [] if format_mode else tools, json_object=format_mode,
                                                  max_output_tokens=MAX_OUTPUT_TOKENS)
        except ModelError as error:
            failure = error
        except TimeoutError:
            failure = ModelError("model_timeout", status="first_token_timeout", unresponsive=True)
        remaining = max_seconds - (clock() - start)
        cut = budget.expired() or remaining <= 0
        output = trace.output_text(reply)
        usage = reply.usage if reply is not None else trace.usage
        output_tokens, estimated = output_token_count(usage, output)
        if trace.output_capped and estimated:
            usage = {**usage, "completion_tokens": output_tokens, "completion_tokens_estimated": True}
        status = "output_cap" if trace.output_capped else "ok"
        if failure:
            status = failure.status
            code = failure.args[0] if failure.args else None
            # 只记我们自己定义的错误码（model_xxx），不记可能带私密内容的原始错误信息。
            model_record["error_code"] = code if isinstance(code, str) and re.fullmatch(r"model_[a-z_]{1,40}", code) else None
        model_record.update(status="budget_cut" if cut else status,
                            latency_ms=max(0, int((clock() - tick) * 1000)), first_token_ms=trace.first_token_ms,
                            streaming=trace.streaming, http_status=trace.http_status, request_id=trace.request_id,
                            usage=usage, output_tokens=output_tokens,
                            finish_reason=redact_model_text(trace.finish_reason),
                            raw_final_output=reply.final if reply is not None else None,
                            output_length=len(output), output_preview=redact_model_text(output, limit=200))
        outcome.model_calls.append(model_record)
        if failure:
            if finalized:
                return stop(finalized)
            if cut:
                return stop("time_budget")
            failures += 1
            if (failures == 1 and failure.unresponsive and remaining >= RETRY_MIN_REMAINING_SECONDS
                    and ((index == 0 and not outcome.tool_calls) or (retry_after_tools() and not retried_after_tools))):
                retried_after_tools = retried_after_tools or bool(outcome.tool_calls)
                continue
            return stop("model_unresponsive" if failure.unresponsive else "model_error")
        failures = 0
        request_marker = {}
        model_record["tool_calls"] = [{"name": call.name, "arguments": call.arguments, "status": "not_executed"}
                                      for call in reply.tool_calls]
        if not reply.tool_calls:
            outcome.raw_final_output = reply.final
        for key, value in reply.usage.items():
            if isinstance(value, (int, float)):
                outcome.usage[key] = outcome.usage.get(key, 0) + value
        if cut:
            return stop("time_budget")
        if changed():
            return stop("version_changed")
        if format_mode and reply.tool_calls:
            if finalized:
                for trace in model_record["tool_calls"]:
                    trace["status"] = finalized
                return stop(finalized)
            if not trace.output_capped:
                model_record["status"] = "invalid_output"
                model_record["validation_errors"] = []
            for trace in model_record["tool_calls"]:
                trace["status"] = "invalid_output"
            return stop("invalid_output")
        if not reply.tool_calls:
            normalized = []
            try:
                outcome.result, outcome.rejected, outcome.raw_result = parse_result(
                    reply.final, user_text=user_text, normalized=normalized)
            except (ValueError, TypeError) as error:
                if normalized:
                    model_record["normalized"] = normalized
                if not trace.output_capped:
                    model_record["status"] = "invalid_output"
                    model_record["validation_errors"] = validation_errors(error)
                    if user_text and user_text in output:
                        model_record["output_preview"] = redact_model_text(output.replace(user_text, "[REDACTED]"), limit=200)
                if finalized:
                    return stop(finalized)
                repairs += 1
                if repairs > 1:
                    return stop("invalid_output")
                format_mode = True
                if not correct(FORMAT_REPAIR_TEXT + (TRUNCATED_TEXT if trace.output_capped else ""), {"repair": "format"}):
                    return stop("tool_budget")
                continue
            outcome.normalized = normalized
            if normalized:
                model_record["normalized"] = normalized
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
            previous_call_id = seen_calls.get(key)
            if previous_call_id is not None and duplicate_reminded:
                pending_stop = "no_progress"
                break
            slot = len(outcome.audited_tool_calls) + len(batch)
            if slot + correction_cost >= max_tool_calls:
                pending_stop = "tool_budget"
                break
            call_id = call.call_id or f"call_{slot}"
            if previous_call_id is None:
                seen_calls[key] = call_id
            else:
                duplicate_reminded = True
            batch.append((call, call_id, previous_call_id))
        if pending_stop:
            for trace in model_record["tool_calls"][len(batch):]:
                trace["status"] = pending_stop
        if not batch:
            if finalize(pending_stop):
                continue
            return stop(pending_stop)
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function",
             "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)}}
            for call, call_id, _ in batch]})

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

        async def collect(index, call, previous_call_id):
            if previous_call_id is None:
                records[index] = await invoke(call)
            else:
                receipt = {"status": DUPLICATE_REMINDER, "previous_tool_call_id": previous_call_id,
                           "message": "这个查询本轮已做过，结果同上；请直接依据已有工具结果给出最终答复"}
                records[index] = {"name": call.name, "arguments": call.arguments, "status": DUPLICATE_REMINDER,
                                  "result": receipt, "latency_ms": 0}
            trace = model_record["tool_calls"][index]
            trace["status"] = records[index]["status"] if records[index] else "version_changed"
            if records[index]:
                trace["latency_ms"] = records[index]["latency_ms"]

        try:
            await asyncio.wait_for(asyncio.gather(*(collect(index, call, previous_call_id)
                                                     for index, (call, _, previous_call_id) in enumerate(batch))),
                                             timeout=max(0.001, max_seconds - (clock() - start)))
        except TimeoutError:
            timed_out = True
            for trace in model_record["tool_calls"][:len(batch)]:
                if trace["status"] == "not_executed":
                    trace["status"] = "timeout"
        batch_stop = None
        for (call, call_id, _), record in zip(batch, records):
            if record is None:
                if timed_out:
                    continue
                batch_stop = "version_changed"
                continue
            outcome.audited_tool_calls.append(record)
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": json.dumps(model_result(call.name, record["result"]),
                                                   ensure_ascii=False, default=str)})
            if record["status"] == DUPLICATE_REMINDER:
                continue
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
            if batch_stop == "no_progress" and finalize(batch_stop):
                continue
            return stop(batch_stop)
        if timed_out:
            return stop("time_budget")
        if pending_stop:
            if finalize(pending_stop):
                continue
            return stop(pending_stop)
