import asyncio
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any

from taskq.client import Client, check_job_type
from taskq.errors import ApiError, TaskqError, TransportError, UsageError, describe
from taskq.job import Job

type Handler = Callable[[Job], Any]

logger = logging.getLogger(__name__)

# Far below the server's 1 MiB body limit even if every character needs escaping.
_MAX_ERROR_CHARS = 10_000


class Worker:
    """Claims jobs one at a time and runs the handler registered for their type.

    A handler receives the `Job` and returns its result, which can be any JSON value. If it
    raises an `Exception` or `asyncio.CancelledError`, the job is reported as failed and the
    worker carries on.

    **Error text.** The `error` of such a job is the exception's class name without its module,
    and its message: `ValueError: boom`. It is the class name alone if the message is empty or
    `str()` of the exception fails. The traceback is only logged by the worker, not sent. If the
    text, class name included, is over 10,000 characters, it is cut there and `... (truncated)` is
    appended. Unpaired surrogates are then replaced by escapes such as `\\ud800`; all other
    characters are kept.

    If a result cannot be delivered, because it is not valid JSON, is too large or the request
    fails, the worker reports the job as failed instead, with an `error` that starts with
    `result could not be reported: `. The server ignores that second report if the result did
    arrive.

    **Lost reports.** Reports are not retried. If the failure report is lost as well, the worker
    logs an error and moves on. Unless one of the reports was applied before its response was
    lost, the job stays `running` forever, because the server does not reclaim jobs. The same
    happens to a job whose claim response is lost, or whose worker process is killed.
    """

    def __init__(self, client: Client, *, poll_interval: float = 1.0) -> None:
        """`poll_interval` is how many seconds to wait after finding no job or no server.

        Raise `UsageError` if it is zero, negative, NaN or more than `threading.TIMEOUT_MAX`.
        """
        if not 0 < poll_interval <= threading.TIMEOUT_MAX:
            raise UsageError(f"invalid poll_interval {poll_interval!r}: must be positive")
        self._client = client
        self._poll_interval = poll_interval
        self._handlers: dict[str, Handler] = {}
        self._stopped = False
        # Not an Event: Event.set() can deadlock when a signal handler interrupts Event.wait().
        self._wakeup: queue.SimpleQueue[None] = queue.SimpleQueue()

    def register(self, job_type: str, handler: Handler) -> None:
        """Run `handler` for jobs of this type. Each type can have only one handler.

        Raise `UsageError` if the type already has a handler, or is not 1 to 64 characters from
        `A-Z a-z 0-9 . _ -`.
        """
        check_job_type(job_type)
        if job_type in self._handlers:
            raise UsageError(f"job type {job_type!r} already has a handler")
        self._handlers[job_type] = handler

    def stop(self) -> None:
        """Make `run` return once the current job, if any, is finished and reported.

        Can be called from a signal handler or another thread, also before `run`. It is final: to
        start again, create a new worker.
        """
        self._stopped = True
        self._wakeup.put(None)

    def run(self) -> None:
        """Process jobs until `stop` is called.

        Raise `UsageError` if no handler is registered, even after `stop`. A `UsageError` while
        polling, for example because the client is closed, is raised as well.

        Connection failures and 5xx responses while polling are logged, and polling continues.
        Any other `ApiError` while polling is raised, because it would not go away by itself.

        KeyboardInterrupt and SystemExit are never swallowed. If one interrupts a handler, the job
        is first reported as failed, so that it does not stay `running`; its `error` starts with
        `worker interrupted: `. If one arrives while the result is being sent, no failure is
        reported and the job may stay `running`. To let the current job finish on Ctrl-C, install
        a signal handler that calls `stop`.
        """
        if not self._handlers:
            raise UsageError("no handlers registered")
        while not self._stopped:
            job = self._claim()
            if job is None:
                self._wait()
            else:
                # Even if stop() was called meanwhile: the job is ours and nobody else can run it.
                self._process(job)

    def _claim(self) -> Job | None:
        try:
            return self._client.claim(self._handlers)
        except TransportError as exc:
            logger.warning("cannot poll for jobs: %s", exc)
        except ApiError as exc:
            if exc.status < 500:
                raise
            logger.warning("cannot poll for jobs: %s", exc)
        return None

    def _wait(self) -> None:
        try:
            self._wakeup.get(timeout=self._poll_interval)
        except queue.Empty:
            pass

    def _process(self, job: Job) -> None:
        try:
            result = self._handlers[job.type](job)
        except (Exception, asyncio.CancelledError) as exc:
            # CancelledError is a BaseException, but here it only means that the handler failed.
            logger.exception("job %s (%s) failed", job.id, job.type)
            self._report_failure(job, describe(exc))
            return
        except BaseException as exc:
            self._report_failure(job, f"worker interrupted: {describe(exc)}")
            raise
        try:
            self._client.complete(job.id, result)
        except TaskqError as exc:
            if isinstance(exc, ApiError) and exc.status in (404, 409):
                # The job is not running any more, so there is nothing left to report.
                logger.error("result of job %s was rejected: %s", job.id, exc)
                return
            # This includes TransportError: the server may close the connection on a body that is
            # too large, so the client does not always see the 413.
            logger.error("cannot report the result of job %s: %s", job.id, exc)
            self._report_failure(job, f"result could not be reported: {exc}")

    def _report_failure(self, job: Job, error: str) -> None:
        try:
            self._client.fail(job.id, _sanitize(error))
        except TaskqError as exc:
            logger.error("cannot report the failure of job %s: %s", job.id, exc)


def _sanitize(error: str) -> str:
    """Make the text short enough to send, and escape surrogates, which UTF-8 cannot encode."""
    if len(error) > _MAX_ERROR_CHARS:
        error = error[:_MAX_ERROR_CHARS] + "... (truncated)"
    return error.encode("utf-8", "backslashreplace").decode("utf-8")
