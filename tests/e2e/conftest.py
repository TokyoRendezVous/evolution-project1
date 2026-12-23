import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from taskq import Client

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server/build/debug/taskq-server"
CLI = ROOT / "cli/target/debug/taskq"
WORKER = Path(__file__).with_name("e2e_worker.py")


def new_type(name: str) -> str:
    """A job type of its own for each test, because an external server may hold other jobs."""
    return f"{name}.{uuid.uuid4().hex}"


def wait_until(
    condition: Callable[[], Any], what: str | Callable[[], str], timeout: float = 10
) -> Any:
    """Poll until `condition` returns something truthy, and return that.

    `what` describes the condition; pass a function to describe the state at the timeout.
    """
    deadline = time.monotonic() + timeout
    while not (value := condition()):
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out waiting for {what if isinstance(what, str) else what()}")
        time.sleep(0.02)
    return value


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """A real server process that can be restarted on the same port."""

    def __init__(self) -> None:
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._process: subprocess.Popen | None = None

    def start(self) -> None:
        assert self._process is None, "already running"
        self._process = subprocess.Popen([SERVER, "--port", str(self.port)])
        wait_until(self._is_ready, "the server to become ready")

    def _is_ready(self) -> bool:
        if self._process.poll() is not None:
            raise RuntimeError(f"server exited with code {self._process.returncode}")
        try:
            return httpx.get(f"{self.url}/healthz").status_code == 200
        except httpx.TransportError:
            return False

    def stop(self) -> None:
        if self._process is None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._process = None


class Cli:
    """Runs the real CLI against one server."""

    def __init__(self, url: str) -> None:
        self._url = url

    def __call__(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [CLI, "--server", self._url, *args],
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def _job(self, *args: str) -> dict[str, Any]:
        result = self(*args)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def submit(self, job_type: str, payload: Any) -> dict[str, Any]:
        return self._job("submit", job_type, "--payload", json.dumps(payload, ensure_ascii=False))

    def get(self, job_id: str) -> dict[str, Any]:
        return self._job("get", job_id)

    def wait_finished(self, job_id: str) -> dict[str, Any]:
        job: dict[str, Any] = {}

        def finished() -> bool:
            nonlocal job
            job = self.get(job_id)
            return job["state"] in ("succeeded", "failed")

        wait_until(finished, lambda: f"job {job_id} to finish; it is {job['state']}")
        return job


class WorkerProcess:
    def __init__(self, url: str, log: Path, handlers: dict[str, str]) -> None:
        self._log = log
        self._log.touch()
        self.process = subprocess.Popen(
            [sys.executable, WORKER, url, log, *(f"{t}={h}" for t, h in handlers.items())]
        )

    def started(self) -> list[str]:
        """Ids of the jobs whose handler was called, in order, repeats included."""
        return self._log.read_text().splitlines()

    def wait_started(self, job_id: str) -> None:
        wait_until(lambda: job_id in self.started(), f"job {job_id} to start")


@pytest.fixture
def server() -> Iterator[Server]:
    """A fresh server under the test's control."""
    if os.environ.get("TASKQ_E2E_URL"):
        pytest.skip("cannot restart the external server given by TASKQ_E2E_URL")
    server = Server()
    try:
        server.start()
        yield server
    finally:
        server.stop()


@pytest.fixture
def server_url(request: pytest.FixtureRequest) -> str:
    """Base URL of a fresh server, or of TASKQ_E2E_URL if that is set."""
    return os.environ.get("TASKQ_E2E_URL") or request.getfixturevalue("server").url


@pytest.fixture
def cli(server_url: str) -> Cli:
    return Cli(server_url)


@pytest.fixture
def client(server_url: str) -> Iterator[Client]:
    with Client(server_url) as client:
        yield client


@pytest.fixture
def start_worker(server_url: str, tmp_path: Path) -> Iterator[Callable[..., WorkerProcess]]:
    """Start worker processes; takes a map from job type to handler name in e2e_worker.py."""
    workers: list[WorkerProcess] = []

    def start(handlers: dict[str, str]) -> WorkerProcess:
        worker = WorkerProcess(server_url, tmp_path / f"worker-{len(workers)}.log", handlers)
        workers.append(worker)
        return worker

    yield start
    for worker in workers:
        worker.process.kill()
        worker.process.wait()
