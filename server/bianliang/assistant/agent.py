import json
from pathlib import Path

from bianliang.assistant.loop import query_loop

PROMPT = Path(__file__).with_name("prompts").joinpath("xiaobianliang.md").read_text(encoding="utf-8")


async def run_agent(client, context, tool_schemas, execute, versions, **budgets):
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str)}]
    return await query_loop(client, messages, tool_schemas, execute, versions, context["versions"], **budgets)
