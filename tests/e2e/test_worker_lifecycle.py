"""Workers that are stopped, killed, overtaken or disconnected."""

import signal
import socket
import struct
from pathlib import Path

from taskq import Client

from conftest import Cli, Server, new_type


def test_stopping_worker_finishes_its_job_and_takes_no_other(
    cli, start_worker, tmp_path: Path
) -> None:
    hold = new_type("hold")
    release = tmp_path / "release"
    worker = start_worker({hold: "hold"})
    current = cli.submit(hold, str(release))["id"]
    waiting = cli.submit(hold, str(release))["id"]
    worker.wait_started(current)

    worker.process.send_signal(signal.SIGTERM)
    assert cli.get(current)["state"] == "running"
    release.touch()

    assert worker.process.wait(timeout=10) == 0
    job = cli.get(current)
    assert (job["state"], job.get("result")) == ("succeeded", "released"), job
    assert cli.get(waiting)["state"] == "queued"

    start_worker({hold: "hold"})
    assert cli.wait_finished(waiting)["state"] == "succeeded"


def test_job_of_a_killed_worker_stays_running(
    cli, client: Client, start_worker, tmp_path: Path
) -> None:
    hold = new_type("hold")
    worker = start_worker({hold: "hold"})
    lost = cli.submit(hold, str(tmp_path / "never"))["id"]
    worker.wait_started(lost)

    worker.process.kill()
    worker.process.wait()

    assert client.claim([hold]) is None
    assert cli.get(lost)["state"] == "running"


def test_worker_survives_a_job_finished_by_someone_else(
    cli, client: Client, start_worker, tmp_path: Path
) -> None:
    hold = new_type("hold")
    release = tmp_path / "release"
    worker = start_worker({hold: "hold"})
    overtaken = cli.submit(hold, str(release))["id"]
    worker.wait_started(overtaken)

    client.complete(overtaken, "first")
    release.touch()  # The worker's report now gets a 409.

    following = cli.submit(hold, str(release))["id"]
    job = cli.wait_finished(following)
    assert (job["state"], job.get("result")) == ("succeeded", "released"), job
    job = cli.get(overtaken)
    assert (job["state"], job.get("result")) == ("succeeded", "first"), job


def test_worker_reconnects_after_a_server_restart(server: Server, start_worker) -> None:
    cli = Cli(server.url)
    echo = new_type("echo")
    worker = start_worker({echo: "echo"})
    before = cli.submit(echo, "before")["id"]
    cli.wait_finished(before)

    server.stop()
    # Stand in for the dead server, to see the worker fail and try again.
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        listener.settimeout(10)
        listener.bind(("127.0.0.1", server.port))
        listener.listen()
        for _ in range(2):
            connection, _ = listener.accept()
            # Reset instead of closing normally, which would leave the port in TIME_WAIT.
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            connection.close()
    server.start()

    after = cli.submit(echo, "after")["id"]
    job = cli.wait_finished(after)
    assert (job["state"], job.get("result")) == ("succeeded", "after"), job
    assert worker.started() == [before, after]
    # Jobs are lost with the server process.
    result = cli("get", before)
    assert result.returncode != 0
    assert "job_not_found" in result.stderr
