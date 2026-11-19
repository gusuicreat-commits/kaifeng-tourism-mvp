from contextlib import nullcontext
import json
from pathlib import Path

from bianliang.assistant.client import OpenAICompatibleClient
from bianliang.assistant.loop import query_loop

PROMPT = Path(__file__).with_name("prompts").joinpath("xiaobianliang.md").read_text(encoding="utf-8")


async def run_agent(client, context, tool_schemas, execute, versions, **budgets):
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str)}]
    async with client.session() if isinstance(client, OpenAICompatibleClient) else nullcontext(client) as scoped:
        return await query_loop(scoped, messages, tool_schemas, execute, versions, context["versions"],
                                user_text=context.get("current_message"), **budgets)
