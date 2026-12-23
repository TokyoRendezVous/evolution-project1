import os
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server/build/debug/taskq-server"
CLI = ROOT / "cli/target/debug/taskq"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"server exited with code {process.returncode}")
        try:
            if httpx.get(f"{url}/healthz").status_code == 200:
                return
        except httpx.TransportError:
            time.sleep(0.05)
    raise TimeoutError("server did not become ready")


@pytest.fixture
def server_url() -> Iterator[str]:
    """Base URL of a fresh server, or of TASKQ_E2E_URL if that is set."""
    if external := os.environ.get("TASKQ_E2E_URL"):
        yield external
        return

    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([SERVER, "--port", str(port)])
    try:
        _wait_ready(url, process)
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@pytest.fixture
def cli(server_url: str):
    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [CLI, "--server", server_url, *args], capture_output=True, text=True, timeout=10
        )

    return run
