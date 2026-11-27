from contextlib import contextmanager
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from bianliang.db import get_session
from bianliang.main import create_app
from tests.conftest import SERVER


@contextmanager
def api_client(sessions):
    app = create_app()

    def dependency():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = dependency
    with TestClient(app) as client:
        yield client


def eventually(check, *, timeout=20):
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        assert time.monotonic() < deadline, "Acceptance condition did not become true before timeout"
        time.sleep(.05)


class Processes:
    def __init__(self, sessions, directory):
        self.directory, self.children = directory, []
        url = sessions.kw["bind"].url
        assert url.database.startswith("bianliang_test_")
        self.env = {name: os.environ[name] for name in ("PATH", "TMPDIR", "LANG") if name in os.environ}
        self.env.update(BL_DATABASE_URL=url.render_as_string(hide_password=False), PYTHONDONTWRITEBYTECODE="1",
                        QWEATHER_ENABLED="false", FLYAI_ENABLED="false", BL_AUTH_ENV="test", BL_TEST_OWNER_HEADER="1")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def start(self, *args):
        log = (self.directory / f"process-{len(self.children)}.log").open("w+")
        process = subprocess.Popen([sys.executable, *args], cwd=SERVER, env=self.env,
                                   stdout=log, stderr=subprocess.STDOUT)
        self.children.append((process, log))
        return process

    def worker(self, *, block=None, lease=3):
        args = ["-m", "tests.acceptance.process_runtime", "--lease-seconds", str(lease)]
        if block:
            args += ["--block-at-engine", str(block)]
        return self.start(*args)

    def api(self):
        process = self.start("-m", "uvicorn", "bianliang.main:app", "--host", "127.0.0.1",
                             "--port", str(self.port), "--no-access-log")
        with self.client() as client:
            def ready():
                assert process.poll() is None, self.log_for(process)
                try:
                    response = client.get("/api/v2/health")
                    return response.is_success and response.json()["database"] == "ok"
                except httpx.TransportError:
                    return False
            eventually(ready)
        return process

    def client(self):
        # Explicit transport keeps these loopback requests separate from the provider network guard.
        class Loopback(httpx.HTTPTransport):
            handle_request = _LOOPBACK_REQUEST

        return httpx.Client(base_url=f"http://127.0.0.1:{self.port}", transport=Loopback(), timeout=5)

    def log_for(self, process):
        log = next(log for child, log in self.children if child is process)
        log.flush()
        return Path(log.name).read_text()

    @staticmethod
    def kill(process):
        process.send_signal(signal.SIGKILL)
        assert process.wait(timeout=5) == -signal.SIGKILL

    def close(self):
        for process, log in reversed(self.children):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            log.close()


_LOOPBACK_REQUEST = httpx.HTTPTransport.handle_request


@pytest.fixture
def processes(planning_database, tmp_path):
    processes = Processes(planning_database, tmp_path)
    try:
        yield processes
    finally:
        processes.close()
