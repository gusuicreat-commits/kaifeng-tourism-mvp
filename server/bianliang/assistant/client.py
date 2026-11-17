from collections import deque
from dataclasses import dataclass, field
import json
import os
from typing import Any, Protocol

import httpx

from bianliang.providers.security import protect_http_logs


class ModelError(Exception):
    pass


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


class ModelClient(Protocol):
    model_name: str

    async def complete(self, messages: list[dict], tools: list[dict], *, json_object: bool = False) -> ModelReply: ...


class ScriptedModelClient:
    model_name = "scripted"

    def __init__(self, script):
        self.script, self.calls = deque(script), []

    async def complete(self, messages, tools, *, json_object=False):
        self.calls.append({"messages": list(messages), "tools": tools, "json_object": json_object})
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


class OpenAICompatibleClient:
    def __init__(self, *, base_url=None, api_key=None, model=None, transport=None, thinking=None):
        self.base_url = (base_url if base_url is not None else os.environ.get("TOURISM_LLM_BASE_URL", "")).rstrip("/")
        self._key = api_key if api_key is not None else os.environ.get("TOURISM_LLM_API_KEY", "")
        self.model_name = model if model is not None else os.environ.get("TOURISM_LLM_MODEL", "")
        self.thinking = (thinking if thinking is not None else os.environ.get("TOURISM_LLM_THINKING", "off")).strip().lower()
        self.transport = transport
        protect_http_logs(self._key)

    async def complete(self, messages, tools, *, json_object=False):
        if not all((self.base_url, self._key, self.model_name)):
            raise ModelError("model_not_configured")
        try:
            async with httpx.AsyncClient(timeout=30, transport=self.transport, follow_redirects=False) as client:
                payload = {"model": self.model_name, "messages": messages}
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
                response = await client.post(f"{self.base_url}/chat/completions", json=payload,
                                             headers={"Authorization": f"Bearer {self._key}"})
                response.raise_for_status()
                body = response.json()
                message = body["choices"][0]["message"]
                calls = []
                for call in message.get("tool_calls", []):
                    arguments = call["function"]["arguments"]
                    try:
                        arguments = json.loads(arguments)
                    except (ValueError, TypeError):
                        pass
                    calls.append(ToolCall(call["function"]["name"], arguments, call["id"]))
                return ModelReply(final=message.get("content"), tool_calls=calls, usage=body.get("usage", {}))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
            raise ModelError("model_request_failed") from None
