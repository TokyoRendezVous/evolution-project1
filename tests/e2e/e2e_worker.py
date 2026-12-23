"""Worker process driven by the end-to-end tests.

Usage: e2e_worker.py URL LOG TYPE=HANDLER...

Appends the id of every job it starts to LOG, one per line, before running the handler.
SIGTERM lets the current job finish.
"""

import signal
import sys
import time
from pathlib import Path
from typing import Any

from taskq import Client, Handler, Job, Worker


def echo(job: Job) -> Any:
    return job.payload


def fail(job: Job) -> Any:
    raise ValueError(job.payload)


def repeat(job: Job) -> str:
    return "x" * job.payload


def hold(job: Job) -> str:
    """Block until the file named by the payload exists."""
    deadline = time.monotonic() + 30
    while not Path(job.payload).exists():
        if time.monotonic() > deadline:
            raise TimeoutError("never released")
        time.sleep(0.01)
    return "released"


HANDLERS: dict[str, Handler] = {"echo": echo, "fail": fail, "repeat": repeat, "hold": hold}


def main() -> None:
    url, log_path, *registrations = sys.argv[1:]

    with Client(url) as client, open(log_path, "a", buffering=1) as log:

        def logged(handler: Handler) -> Handler:
            def run(job: Job) -> Any:
                log.write(f"{job.id}\n")
                return handler(job)

            return run

        worker = Worker(client, poll_interval=0.05)
        for registration in registrations:
            job_type, name = registration.split("=")
            worker.register(job_type, logged(HANDLERS[name]))
        signal.signal(signal.SIGTERM, lambda signum, frame: worker.stop())
        worker.run()


if __name__ == "__main__":
    main()
