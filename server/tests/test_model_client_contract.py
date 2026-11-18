import ast
import asyncio
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

import pytest

from bianliang.assistant.client import MAX_OUTPUT_TOKENS
from bianliang.assistant.loop import query_loop
from bianliang.assistant.tools import result


ROOT = Path(__file__).resolve().parents[2]


def test_model_clients_accept_explicit_output_cap():
    checked, missing = [], []
    for directory in ("server", "frontend/tests", "scripts"):
        for path in sorted((ROOT / directory).rglob("*.py")):
            for cls in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if not isinstance(cls, ast.ClassDef):
                    continue
                for method in cls.body:
                    if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or method.name != "complete":
                        continue
                    arguments = method.args
                    keyword_names = {arg.arg for arg in (*arguments.args, *arguments.kwonlyargs)}
                    positional_names = {arg.arg for arg in (*arguments.posonlyargs, *arguments.args)}
                    if not {"messages", "tools"} <= positional_names:
                        continue
                    location = f"{path.relative_to(ROOT)}:{method.lineno} ({cls.name})"
                    checked.append(location)
                    if "max_output_tokens" not in keyword_names:
                        missing.append(location)
    assert checked
    assert not missing, "Missing max_output_tokens keyword: " + ", ".join(missing)


@pytest.mark.parametrize("title,capped", [("开封府", False), ("汴" * (MAX_OUTPUT_TOKENS + 1), True)])
def test_browser_model_uses_dialogue_output_cap(title, capped):
    path = ROOT / "frontend/tests/v2/run_server.py"
    spec = spec_from_file_location("v2_browser_run_server", path)
    browser_server = module_from_spec(spec)
    spec.loader.exec_module(browser_server)
    context = {"current_message": "开放时间", "page_context": {"item_id": "place:test"}}
    messages = [{"role": "system", "content": ""}, {"role": "user", "content": json.dumps(context)}]

    async def execute(name, arguments):
        assert (name, arguments["item_id"]) == ("catalog_detail", "place:test")
        return result(data={"title": title})

    outcome = asyncio.run(query_loop(browser_server.TextScriptedModel(), messages, [{"type": "function"}],
                                     execute, dict, {}))
    if capped:
        first_reply, repair = outcome.model_calls[1:]
        assert outcome.stop_reason == "invalid_output"
        assert [first_reply["status"], repair["status"]] == ["output_cap", "output_cap"]
        assert repair["purpose"] == "format"
        assert first_reply["output_tokens"] == MAX_OUTPUT_TOKENS
        assert first_reply["output_length"] > MAX_OUTPUT_TOKENS
        assert title not in first_reply["raw_final_output"]
    else:
        assert outcome.stop_reason == "final"
        assert [record["status"] for record in outcome.model_calls] == ["ok", "ok"]
        assert title in outcome.result.answer.text
