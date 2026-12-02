import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field
import json
import os
from typing import Any, Protocol

import httpx

from bianliang.providers.security import protect_http_logs, redactor


# Only visitor-visible content and tool fragments reset the inactivity deadline.
FIRST_TOKEN_TIMEOUT_SECONDS = 8
STALL_TIMEOUT_SECONDS = 8
RETRY_MIN_REMAINING_SECONDS = 12
TURN_BUDGET_SECONDS = 40
# Normal assistant replies use at most 320 tokens. Leave room for larger valid results.
MAX_OUTPUT_TOKENS = 600
# Approximate one token per four ASCII characters or one non-ASCII character.
TOKEN_UNITS = 4


class ModelError(Exception):
    def __init__(self, code, *, status="model_error", unresponsive=False):
        super().__init__(code)
        self.status = status
        self.unresponsive = unresponsive


@dataclass
class ToolCall:
    name: str
    arguments: Any = field(default_factory=dict)
    call_id: str = ""


@dataclass
class ModelReply:
    final: Any = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


@dataclass
class ModelCallTrace:
    clock: Callable[[], float]
    started: float
    first_token_ms: int | None = None
    streaming: bool = False
    http_status: int | None = None
    request_id: str | None = None
    usage: dict = field(default_factory=dict)
    output: list[str] = field(default_factory=list)
    finish_reason: str | None = None
    local_cap: bool = False

    @property
    def output_capped(self):
        return self.local_cap or self.finish_reason == "length"

    def observe(self, fragments):
        if self.first_token_ms is None:
            self.first_token_ms = max(0, int((self.clock() - self.started) * 1000))
        self.output.extend(fragments)

    def output_text(self, reply):
        if self.output or reply is None:
            return "".join(self.output)
        parts = [reply.final] if reply.final is not None else []
        for call in reply.tool_calls:
            parts.extend((call.call_id, call.name, call.arguments))
        return "".join(part if isinstance(part, str) else json.dumps(part, ensure_ascii=False) for part in parts)


def redact_model_text(value, *, limit=None):
    if value is None:
        return None
    return redactor.clean(value).encode("utf-8", "replace").decode().replace("\x00", "\ufffd")[:limit]


def output_token_count(usage, output):
    reported = usage.get("completion_tokens")
    if type(reported) is int and reported >= 0:
        return reported, False
    units = sum(1 if char.isascii() else TOKEN_UNITS for char in output)
    return (units + TOKEN_UNITS - 1) // TOKEN_UNITS, True


_active_trace: ContextVar[ModelCallTrace | None] = ContextVar("model_call_trace", default=None)


@contextmanager
def trace_model_call(trace):
    token = _active_trace.set(trace)
    try:
        yield
    finally:
        _active_trace.reset(token)


class ModelClient(Protocol):
    model_name: str

    async def complete(self, messages: list[dict], tools: list[dict], *, json_object: bool = False,
                       max_output_tokens: int | None) -> ModelReply:
        """Require an explicit output cap, or None for no client-side cap."""
        ...


class ScriptedModelClient:
    model_name = "scripted"

    def __init__(self, script):
        self.script, self.calls = deque(script), []

    async def complete(self, messages, tools, *, json_object=False, max_output_tokens=None):
        self.calls.append({"messages": list(messages), "tools": tools, "json_object": json_object,
                           "max_output_tokens": max_output_tokens})
        if not self.script:
            raise ModelError("script_exhausted")
        value = self.script.popleft()
        if callable(value):
            value = value(messages, tools)
            if hasattr(value, "__await__"):
                value = await value
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, ModelReply) else ModelReply(final=value)


def turn_budget():
    # 一句话（含查资料与修复）的总时限。默认 40 秒；中转站每次调用固定较慢，可用环境变量单独放宽（12-02 用户同意）。
    try:
        seconds = float(os.environ.get("TOURISM_LLM_TURN_BUDGET", TURN_BUDGET_SECONDS))
    except ValueError:
        return TURN_BUDGET_SECONDS
    return min(max(seconds, 10), 90)


def first_token_timeout():
    try:
        seconds = float(os.environ.get("TOURISM_LLM_FIRST_TOKEN_TIMEOUT", FIRST_TOKEN_TIMEOUT_SECONDS))
    except ValueError:
        return FIRST_TOKEN_TIMEOUT_SECONDS
    return min(max(seconds, 1), 30)


class OpenAICompatibleClient:
    def __init__(self, *, base_url=None, api_key=None, model=None, transport=None, thinking=None):
        self.base_url = (base_url if base_url is not None else os.environ.get("TOURISM_LLM_BASE_URL", "")).rstrip("/")
        self._key = api_key if api_key is not None else os.environ.get("TOURISM_LLM_API_KEY", "")
        self.model_name = model if model is not None else os.environ.get("TOURISM_LLM_MODEL", "")
        self.thinking = (thinking if thinking is not None else os.environ.get("TOURISM_LLM_THINKING", "off")).strip().lower()
        # 首字等待默认 8 秒（百炼）；经中转站等较慢的接口时可用环境变量放宽，最多 30 秒。
        self.first_token_timeout = first_token_timeout()
        self.transport = transport
        self._http = None
        protect_http_logs(self._key)

    @asynccontextmanager
    async def session(self):
        if self._http is not None:
            yield self
            return
        async with httpx.AsyncClient(timeout=30, transport=self.transport, follow_redirects=False) as http:
            scoped = copy(self)
            scoped._http = http
            yield scoped

    def _payload(self, messages, tools, json_object, max_output_tokens):
        payload = {"model": self.model_name, "messages": messages, "stream": True,
                   "stream_options": {"include_usage": True}}
        if max_output_tokens is not None:
            payload["max_tokens"] = max_output_tokens
        if self.thinking != "on":
            model = self.model_name.lower()
            if model.startswith("qwen"):
                payload["enable_thinking"] = False
            elif model == "kimi-k2.6":
                payload["thinking"] = {"type": "disabled"}
        if tools:
            payload.update(tools=tools, tool_choice="auto")
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def complete(self, messages, tools, *, json_object=False, max_output_tokens=None):
        if not all((self.base_url, self._key, self.model_name)):
            raise ModelError("model_not_configured")
        trace = _active_trace.get()
        loop = asyncio.get_running_loop()
        state = trace if trace is not None else ModelCallTrace(loop.time, loop.time())
        idle = asyncio.timeout(self.first_token_timeout)
        try:
            async with idle, self.session() as client:
                payload = self._payload(messages, tools, json_object, max_output_tokens)
                return await client._request(payload, state, idle)
        except TimeoutError:
            if not idle.expired():
                raise
            status = "first_token_timeout" if state.first_token_ms is None else "stall_timeout"
            raise ModelError(status, status=status, unresponsive=True) from None
        except (httpx.NetworkError, httpx.ConnectTimeout, httpx.ProxyError):
            raise ModelError("model_connection_failed", unresponsive=True) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ModelError("model_request_failed") from None

    async def _request(self, payload, trace, idle):
        trace.streaming = True
        async with self._http.stream("POST", f"{self.base_url}/chat/completions", json=payload,
                                     headers={"Authorization": f"Bearer {self._key}"}) as response:
            trace.http_status = response.status_code
            trace.request_id = next((response.headers[name] for name in (
                "x-request-id", "request-id", "x-dashscope-request-id", "x-acs-request-id"
            ) if name in response.headers), None)
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "text/event-stream":
                return await stream_reply(response, trace, idle, payload.get("max_tokens"))
            trace.streaming = False
            await response.aread()
            return json_reply(response.json(), trace, payload.get("max_tokens"))


def json_reply(body, trace, max_output_tokens):
    choice = body["choices"][0]
    message = choice["message"]
    trace.finish_reason = choice.get("finish_reason")
    trace.usage = model_usage(body.get("usage"))
    content = fit_reply_content(message.get("content"), max_output_tokens, trace=trace)
    fragments = [content] if isinstance(content, str) and content else []
    calls = []
    for call in message.get("tool_calls") or []:
        function = call["function"]
        name, arguments, call_id = function["name"], function["arguments"], call["id"]
        calls.append(tool_call(name, arguments, call_id))
        fragments.extend((call_id, name, arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)))
    if fragments:
        trace.observe(fragments)
    return model_reply(content, calls, trace, max_output_tokens)


def model_reply(content, calls, trace, max_output_tokens):
    if max_output_tokens is not None and trace.output_capped:
        calls = [call for call in calls if call.call_id and call.name and isinstance(call.arguments, dict)]
    return ModelReply(content, calls, trace.usage)


def tool_call(name, arguments, call_id):
    try:
        arguments = json.loads(arguments)
    except (ValueError, TypeError):
        pass
    return ToolCall(name, arguments, call_id)


def model_usage(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ModelError("model_usage_invalid")
    return value


async def sse_data(response):
    lines = []
    async for line in response.aiter_lines():
        if not line and lines:
            yield "\n".join(lines)
            lines.clear()
        elif line == "data" or line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
    if lines:
        yield "\n".join(lines)


def fit_content(text, remaining_units):
    for index, char in enumerate(text):
        cost = 1 if char.isascii() else TOKEN_UNITS
        if cost > remaining_units:
            return text[:index], remaining_units, True
        remaining_units -= cost
    return text, remaining_units, False


def fit_reply_content(content, max_output_tokens, *, trace=None):
    if max_output_tokens is None or not isinstance(content, str):
        return content
    content, _, capped = fit_content(content, max_output_tokens * TOKEN_UNITS)
    trace = trace if trace is not None else _active_trace.get()
    if trace is not None:
        trace.local_cap = capped
    return content


async def stream_reply(response, trace, idle, max_output_tokens):
    content, tools, finished = [], {}, False
    remaining_units = max_output_tokens * TOKEN_UNITS if max_output_tokens is not None else None
    deadline = asyncio.get_running_loop().time
    async for data in sse_data(response):
        if data.strip() == "[DONE]":
            finished = True
            break
        packet = json.loads(data)
        if packet.get("error"):
            raise ModelError("model_stream_failed")
        if packet.get("usage") is not None:
            trace.usage = model_usage(packet["usage"])
        for choice in packet.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            if choice.get("finish_reason"):
                trace.finish_reason = choice["finish_reason"]
                finished = True
            if remaining_units is not None and isinstance(delta.get("content"), str):
                delta["content"], remaining_units, trace.local_cap = fit_content(delta["content"], remaining_units)
            fragments = merge_delta(delta, content, tools)
            if fragments:
                trace.observe(fragments)
                idle.reschedule(deadline() + STALL_TIMEOUT_SECONDS)
            if trace.local_cap:
                break
        if trace.local_cap:
            break
    if not finished and not trace.local_cap:
        raise ModelError("model_stream_incomplete")
    calls = [tool_call("".join(parts["name"]), "".join(parts["arguments"]), "".join(parts["id"]))
             for _, parts in sorted(tools.items())]
    return model_reply("".join(content) if content else None, calls, trace, max_output_tokens)


def merge_delta(delta, content, tools):
    fragments = []
    if isinstance(delta.get("content"), str):
        content.append(delta["content"])
        if delta["content"]:
            fragments.append(delta["content"])
    for call in delta.get("tool_calls") or []:
        parts = tools.setdefault(call["index"], {"id": [], "name": [], "arguments": []})
        function = call.get("function") or {}
        for name, value in (("id", call.get("id")), ("name", function.get("name")), ("arguments", function.get("arguments"))):
            if value:
                parts[name].append(value)
                fragments.append(value)
    return fragments
