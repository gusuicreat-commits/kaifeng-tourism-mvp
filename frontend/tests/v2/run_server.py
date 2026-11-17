"""Disposable PostgreSQL and offline server processes for F1 browser acceptance."""
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "server"
ADMIN = "postgresql://bianliang@127.0.0.1:5433/postgres"


def offline_environment():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for key in ("AMAP_WEB_SERVICE_KEY", "QWEATHER_API_KEY", "FLYAI_API_KEY", "FLYAI_CLI_PATH"):
        env[key] = ""
    env.update(QWEATHER_ENABLED="false", FLYAI_ENABLED="false")
    return env


def reject_network(*args, **kwargs):
    raise AssertionError("F1 browser acceptance cannot call external services")


def child(role):
    sys.path.insert(0, str(SERVER))
    import httpx

    httpx.HTTPTransport.handle_request = reject_network
    if role == "--api":
        import uvicorn
        uvicorn.run("bianliang.main:app", host="127.0.0.1", port=8127, access_log=False)
    else:
        from bianliang.jobs.worker import Worker
        worker = Worker(poll_seconds=0.2)
        signal.signal(signal.SIGTERM, worker.request_stop)
        signal.signal(signal.SIGINT, worker.request_stop)
        worker.run()


def main():
    if len(sys.argv) > 1:
        child(sys.argv[1])
        return
    name = "bianliang_f1_e2e_" + secrets.token_hex(5)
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
                            "--frontend-data", str(ROOT / "frontend/src/data"), "--apply"], cwd=SERVER, env=env, check=True,
                           stdout=subprocess.DEVNULL)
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
