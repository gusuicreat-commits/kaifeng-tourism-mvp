"""Disposable PostgreSQL and offline server processes for v2 browser acceptance."""
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "server"
ADMIN = "postgresql://bianliang@127.0.0.1:5433/postgres"


def offline_environment():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for key in ("AMAP_WEB_SERVICE_KEY", "QWEATHER_API_KEY", "FLYAI_API_KEY", "FLYAI_CLI_PATH"):
        env[key] = ""
    for key in ("TOURISM_LLM_API_KEY", "TOURISM_LLM_BASE_URL", "TOURISM_LLM_MODEL", "DASHSCOPE_API_KEY"):
        env[key] = ""
    env.update(QWEATHER_ENABLED="false", FLYAI_ENABLED="false")
    return env


def reject_network(*args, **kwargs):
    raise AssertionError("v2 browser acceptance cannot call external services")


class TextScriptedModel:
    model_name = "f2-scripted"

    async def complete(self, messages, tools, *, json_object=False, max_output_tokens=None):
        from bianliang.assistant.client import ModelError, ModelReply, ToolCall, fit_reply_content
        from bianliang.assistant.contract import AgentResult

        context = json.loads(messages[1]["content"])
        text = context["current_message"]
        if text == "测试模型不可用":
            raise ModelError("offline_test")
        calls = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
        if "开放时间" in text:
            if not calls:
                page = context.get("page_context") or {}
                return ModelReply(tool_calls=[ToolCall("catalog_detail", {
                    "item_id": page["item_id"], "date": page.get("date", "2026-10-27"),
                })])
            data = calls[0]["data"]
            rules = data.get("opening", {}).get("items", [])
            clock = lambda value: datetime.fromisoformat(value).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
            answer = "；".join(f"{clock(row['opens_at'])}—{clock(row['closes_at'])}" for row in rules if row.get("opens_at") and row.get("closes_at")) or "开放时间资料待补"
            result = {"intents": [{"kind": "question"}], "answer": {
                "text": f"{data['title']} 2026-10-27 开放时间：\n{answer}。资料适用性以页面核验状态为准。",
                "evidence": [0],
            }}
        elif text == "两个人，坐公交":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "party", "state": "value", "value": {"size": 2}, "quote": "两个人"},
                {"field": "transport_modes", "state": "value", "value": ["transit"], "quote": "公交"},
            ]}
        elif text == "2031年11月20日下午自己逛":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "day_windows", "state": "value", "quote": text,
                 "value": {"overrides": {"2031-11-20": {"end": "12:00"}}}},
            ]}
        elif text == "第二天我们想十点再出发":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "day_windows", "state": "value", "quote": "十点再出发",
                 "value": {"overrides": {"2031-11-20": {"start": "10:00"}}}},
            ]}
        elif text == "把候补改为想去":
            backup = next(row for row in context["basket"] if row["priority"] == "backup")
            result = {"intents": [{"kind": "interest_change"}], "interest_changes": [
                {"action": "adopt_backup", "item_id": backup["item_id"], "priority": "want", "quote": text},
            ]}
        elif text == "把清明上河园加入想去":
            if not calls:
                return ModelReply(tool_calls=[ToolCall("catalog_search", {"q": "清明上河园", "type": "place"})])
            garden = next(row for row in calls[0]["data"]["items"] if row["title"] == "清明上河园")
            result = {"intents": [{"kind": "interest_change"}], "interest_changes": [
                {"action": "add", "item_id": garden["item_id"], "quote": text},
            ]}
        elif text == "把清明上河园从素材篮移除":
            garden = next(row for row in context["basket"] if row["title"] == "清明上河园")
            result = {"intents": [{"kind": "interest_change"}], "interest_changes": [
                {"action": "remove", "item_id": garden["item_id"], "quote": text},
            ]}
        elif text == "最多步行五公里":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "walking_limit", "state": "value", "value": {"max_km": 5}, "strength": "hard", "quote": text},
            ]}
        elif text == "我妈腿脚不好，走不了太远":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "walking_limit", "state": "value", "value": {"max_km": 2}, "strength": "hard", "quote": "走不了太远"},
            ]}
        elif text == "预算三百元":
            result = {"intents": [{"kind": "requirement_update"}], "requirement_changes": [
                {"field": "budget", "state": "value", "value": {"amount_minor": 30000, "currency": "CNY"}, "quote": text},
            ]}
        elif text == "我们俩明天下午想在开封逛半天":
            result = {"intents": [{"kind": "planning_request"}], "requirement_changes": [
                {"field": "party", "state": "value", "value": {"size": 2}, "quote": "我们俩"},
            ], "arrange_request": {"day_ref": "tomorrow", "period": "afternoon", "duration": "half_day", "quote": text}}
        elif text == "周末两天都想出去转转，帮我安排":
            result = {"intents": [{"kind": "planning_request"}], "arrange_request": {"date_quote": "周末", "quote": text}}
        elif text == "帮我安排":
            result = {"intents": [{"kind": "planning_request"}], "questions": [
                {"fields": ["dates", "party"], "card": {"title": "请填日期和人数"}, "reason": "条件未齐"},
            ]}
        elif text == "调整游玩偏好":
            result = {"intents": [{"kind": "feedback"}], "questions": [
                {"fields": ["walking_limit", "pace", "rest"], "card": {"title": "调整游玩偏好"}, "reason": "偏好待确认"},
            ]}
        elif text == "可以":
            result = {"intents": [{"kind": "feedback"}]}
        else:
            result = {"intents": [{"kind": "smalltalk"}], "answer": {"text": "可以继续用页面操作，或告诉我你的旅行想法。", "basis": "none"}}
        content = AgentResult.model_validate(result).model_dump_json()
        return ModelReply(final=fit_reply_content(content, max_output_tokens))


def child(role):
    sys.path.insert(0, str(SERVER))
    if role == "--seed-f3":
        from f3_fixture import seed
        seed()
        from f8_fixture import seed as seed_f8
        seed_f8()
        return
    import httpx

    httpx.HTTPTransport.handle_request = reject_network
    httpx.AsyncHTTPTransport.handle_async_request = reject_network
    if role == "--api":
        import uvicorn
        from bianliang.main import app
        if os.environ.get("BL_TEST_F3_FIXTURES") == "1":
            from bianliang.itinerary import confirmation
            from bianliang.providers.api import get_providers
            from f3_fixture import providers
            confirmation.current_time = lambda: datetime(2026, 10, 27, 9, tzinfo=ZoneInfo("Asia/Shanghai"))
            app.dependency_overrides[get_providers] = providers
        if os.environ.get("BL_TEST_SCRIPTED_MODEL") == "1":
            from bianliang.workflow.api import get_model_client
            app.dependency_overrides[get_model_client] = TextScriptedModel
        uvicorn.run(app, host="127.0.0.1", port=8127, access_log=False)
    else:
        from bianliang.jobs.worker import Worker
        from f3_fixture import handlers
        worker = Worker(poll_seconds=0.2, handlers=handlers() if os.environ.get("BL_TEST_F3_FIXTURES") == "1" else None)
        signal.signal(signal.SIGTERM, worker.request_stop)
        signal.signal(signal.SIGINT, worker.request_stop)
        worker.run()


def main():
    if len(sys.argv) > 1:
        child(sys.argv[1])
        return
    name = "bianliang_v2_e2e_" + secrets.token_hex(5)
    env = offline_environment()
    env["BL_DATABASE_URL"] = f"postgresql+psycopg://bianliang@127.0.0.1:5433/{name}"
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    children = []
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        print(f"F1 created temporary database: {name}", flush=True)
        try:
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=SERVER, env=env, check=True)
            subprocess.run([sys.executable, "-m", "bianliang.content.legacy_import", "--sqlite", str(ROOT / "data/tourism.sqlite3"),
                            "--frontend-data", str(ROOT / "data/legacy-import"), "--apply"], cwd=SERVER, env=env, check=True,
                           stdout=subprocess.DEVNULL)
            if env.get("BL_TEST_F3_FIXTURES") == "1":
                subprocess.run([sys.executable, str(Path(__file__).resolve()), "--seed-f3"], cwd=SERVER, env=env, check=True)
            for role in ("--api", "--worker"):
                children.append(subprocess.Popen([sys.executable, str(Path(__file__).resolve()), role], cwd=SERVER, env=env))
            while not stop.wait(0.3):
                if any(process.poll() is not None for process in children):
                    raise RuntimeError("F1 API or worker exited unexpectedly")
        finally:
            for process in children:
                if process.poll() is None:
                    process.terminate()
            for process in children:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            print(f"F1 removed temporary database: {name}", flush=True)


if __name__ == "__main__":
    main()
