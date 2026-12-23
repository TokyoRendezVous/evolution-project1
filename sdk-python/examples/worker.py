"""Example worker for two simple job types.

Run it from `sdk-python/` with `uv run python examples/worker.py`, then submit jobs:

    text.upper  payload: a string            result: the string in upper case
    math.sum    payload: a list of numbers   result: their sum

Ctrl-C lets the current job finish; pressing it again interrupts the job.
"""

import argparse
import logging
import signal
from types import FrameType

from taskq import Client, Job, Worker


def upper(job: Job) -> str:
    if not isinstance(job.payload, str):
        raise ValueError("payload must be a string")
    return job.payload.upper()


def add(job: Job) -> float:
    return sum(job.payload)


def build_worker(client: Client, poll_interval: float) -> Worker:
    worker = Worker(client, poll_interval=poll_interval)
    worker.register("text.upper", upper)
    worker.register("math.sum", add)
    return worker


def main() -> None:
    parser = argparse.ArgumentParser(description="Example taskq worker")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--poll-interval", type=float, default=1.0, metavar="SECONDS")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # It logs every poll.

    with Client(args.url) as client:
        worker = build_worker(client, args.poll_interval)

        def request_stop(signum: int, frame: FrameType | None) -> None:
            signal.signal(signal.SIGINT, signal.default_int_handler)
            worker.stop()

        signal.signal(signal.SIGINT, request_stop)
        signal.signal(signal.SIGTERM, request_stop)
        logging.info("waiting for jobs from %s", args.url)
        worker.run()
    logging.info("stopped")


if __name__ == "__main__":
    main()
