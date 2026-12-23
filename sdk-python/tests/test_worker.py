import asyncio
import json
import math
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from fake_server import JOB_ID, FakeServer, Reply, error, ok

from taskq import ApiError, Job, UsageError, Worker

COMPLETE = f"/v1/jobs/{JOB_ID}/complete"
FAIL = f"/v1/jobs/{JOB_ID}/fail"
TIMEOUT = 5.0  # Only reached if a test fails.
FOREVER = 3600.0  # A poll interval that no test may sit out.


def run(
    handler: Callable[[Job], Any], *replies: Reply, poll_interval: float = 0.001
) -> list[tuple[str, str, Any]]:
    """Run a worker for `echo` until the replies are used up, and return what it sent."""

    def last_poll() -> httpx.Response:
        worker.stop()
        return httpx.Response(204)

    server = FakeServer(*replies, last_poll)
    worker = Worker(server.client(), poll_interval=poll_interval)
    worker.register("echo", handler)
    worker.run()
    sent = server.sent()
    assert sent.pop() == ("POST", "/v1/jobs/claim", {"types": ["echo"]})
    return sent


def reports(sent: list[tuple[str, str, Any]]) -> list[tuple[str, Any]]:
    return [(path, body) for _, path, body in sent if path != "/v1/jobs/claim"]


def boom(_: Job) -> None:
    raise ValueError("boom")


def test_dispatches_by_type_and_reports_results() -> None:
    server = FakeServer(
        ok(type="b", payload=1),
        ok("succeeded", result=None),
        ok(type="a", payload=2),
        lambda: worker.stop() or ok("succeeded", result=None),
    )
    worker = Worker(server.client())
    worker.register("a", lambda j: ["a", j.payload])
    worker.register("b", lambda j: ["b", j.payload])
    worker.run()
    claim = ("POST", "/v1/jobs/claim", {"types": ["a", "b"]})
    assert server.sent() == [
        claim,
        ("POST", COMPLETE, {"result": ["b", 1]}),
        claim,
        ("POST", COMPLETE, {"result": ["a", 2]}),
    ]


def test_handler_without_a_return_value_completes_with_null() -> None:
    sent = run(lambda _: None, ok(), ok("succeeded", result=None))
    assert reports(sent) == [(COMPLETE, {"result": None})]


def test_run_without_handlers_sends_nothing() -> None:
    server = FakeServer()
    with pytest.raises(UsageError):
        Worker(server.client()).run()
    assert server.requests == []


def test_run_without_handlers_is_rejected_even_after_stop() -> None:
    worker = Worker(FakeServer().client())
    worker.stop()
    with pytest.raises(UsageError):
        worker.run()


def test_run_with_a_closed_client_is_a_usage_error() -> None:
    server = FakeServer()
    client = server.client()
    worker = Worker(client)
    worker.register("echo", boom)
    client.close()
    with pytest.raises(UsageError, match="closed"):
        worker.run()
    assert server.requests == []


def test_register_rejects_invalid_and_duplicate_types() -> None:
    worker = Worker(FakeServer().client())
    worker.register("echo", boom)
    worker.register("Az09._-" + "a" * 57, boom)
    for job_type in ("echo", "echo\n", "", "a b", "é", "a" * 65):
        with pytest.raises(UsageError):
            worker.register(job_type, boom)


@pytest.mark.parametrize("interval", [0, -1, math.nan, math.inf, threading.TIMEOUT_MAX * 2])
def test_invalid_poll_interval_is_rejected(interval: float) -> None:
    with pytest.raises(UsageError):
        Worker(FakeServer().client(), poll_interval=interval)


def test_longest_poll_interval_is_accepted() -> None:
    Worker(FakeServer().client(), poll_interval=threading.TIMEOUT_MAX)


def test_waits_the_poll_interval_when_there_is_no_job() -> None:
    start = time.monotonic()
    run(boom, httpx.Response(204), httpx.Response(204), poll_interval=0.05)
    assert time.monotonic() - start >= 0.09


def test_handler_exception_is_reported_and_the_worker_continues() -> None:
    sent = run(boom, ok(), ok("failed", error=""), ok(), ok("failed", error=""))
    assert reports(sent) == [(FAIL, {"error": "ValueError: boom"})] * 2


def test_cancelled_error_is_an_ordinary_failure() -> None:
    def handler(_: Job) -> None:
        raise asyncio.CancelledError

    sent = run(handler, ok(), ok("failed", error=""), ok(), ok("failed", error=""))
    assert reports(sent) == [(FAIL, {"error": "CancelledError"})] * 2


def test_exception_that_cannot_be_printed_is_reported(unprintable: type[Exception]) -> None:
    def handler(_: Job) -> None:
        raise unprintable

    sent = run(handler, ok(), ok("failed", error=""))
    assert reports(sent) == [(FAIL, {"error": "Unprintable"})]


@pytest.mark.parametrize("char", ["x", "\0", "\ud800", "😀"])
def test_error_text_is_always_sendable(char: str) -> None:
    def handler(_: Job) -> None:
        raise ValueError(char * 2_000_000)

    [(path, body)] = reports(run(handler, ok(), ok("failed", error="")))
    assert path == FAIL
    assert body["error"].startswith("ValueError: ")
    assert body["error"].endswith("... (truncated)")
    assert len(json.dumps(body)) < 1_048_576


def test_error_text_is_cut_after_10_000_characters() -> None:
    def handler(job: Job) -> None:
        raise ValueError("x" * job.payload)

    longest = 10_000 - len("ValueError: ")
    failed = ok("failed", error="")
    sent = run(handler, ok(payload=longest), failed, ok(payload=longest + 1), failed)
    kept = "ValueError: " + "x" * longest
    assert reports(sent) == [
        (FAIL, {"error": kept}),
        (FAIL, {"error": kept + "... (truncated)"}),
    ]


def test_error_text_has_no_module_and_keeps_special_characters() -> None:
    def handler(_: Job) -> None:
        raise httpx.ReadError('a\n\t\0"\\é😀')

    sent = run(handler, ok(), ok("failed", error=""))
    assert reports(sent) == [(FAIL, {"error": 'ReadError: a\n\t\0"\\é😀'})]


def test_surrogates_in_error_text_are_escaped() -> None:
    def handler(_: Job) -> None:
        raise ValueError("bad \ud800 text")

    sent = run(handler, ok(), ok("failed", error=""))
    assert reports(sent) == [(FAIL, {"error": "ValueError: bad \\ud800 text"})]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
def test_interrupt_in_handler_is_reported_and_propagates(interrupt: type[BaseException]) -> None:
    def handler(_: Job) -> None:
        raise interrupt

    server = FakeServer(ok(), ok("failed", error=""))
    worker = Worker(server.client())
    worker.register("echo", handler)
    with pytest.raises(interrupt):
        worker.run()
    expected = {"error": f"worker interrupted: {interrupt.__name__}"}
    assert reports(server.sent()) == [(FAIL, expected)]


@pytest.mark.parametrize("result", [math.nan, "\ud800", {1}, object()], ids=repr)
def test_unserializable_result_is_reported_as_failure(result: Any) -> None:
    [(path, body)] = reports(run(lambda _: result, ok(), ok("failed", error="")))
    assert path == FAIL
    assert body["error"].startswith("result could not be reported: ")


def test_result_whose_serialization_error_cannot_be_printed(unprintable: type[Exception]) -> None:
    class Broken(dict[str, int]):
        def items(self) -> Any:
            raise unprintable

    [(path, body)] = reports(run(lambda _: Broken(a=1), ok(), ok("failed", error="")))
    assert path == FAIL
    assert body["error"].endswith(": Unprintable")


@pytest.mark.parametrize(
    "reply",
    [
        error(413, "payload_too_large"),
        error(400, "invalid_json"),
        httpx.Response(500),
        httpx.WriteError("broken pipe"),
        httpx.ReadError("connection reset"),
    ],
    ids=["413", "400", "500", "write-error", "read-error"],
)
def test_undeliverable_result_is_reported_as_failure(reply: Reply) -> None:
    sent = reports(run(lambda _: "big", ok(), reply, ok("failed", error="")))
    assert [path for path, _ in sent] == [COMPLETE, FAIL]
    assert sent[1][1]["error"].startswith("result could not be reported: ")


@pytest.mark.parametrize("reply", [error(404, "job_not_found"), error(409, "invalid_state")])
def test_result_for_a_job_that_is_not_running_is_dropped(reply: Reply) -> None:
    assert reports(run(lambda _: 1, ok(), reply)) == [(COMPLETE, {"result": 1})]


@pytest.mark.parametrize("reply", [httpx.ConnectError("refused"), error(409, "invalid_state")])
def test_lost_failure_report_is_logged_and_not_retried(
    reply: Reply, caplog: pytest.LogCaptureFixture
) -> None:
    assert len(reports(run(boom, ok(), reply))) == 1
    assert f"cannot report the failure of job {JOB_ID}" in caplog.text


def test_polling_survives_connection_and_server_errors() -> None:
    sent = run(
        lambda _: 1,
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("timed out"),
        httpx.Response(503),
        ok(),
        ok("succeeded", result=1),
    )
    assert reports(sent) == [(COMPLETE, {"result": 1})]


def test_polling_stops_on_a_permanent_error() -> None:
    worker = Worker(FakeServer(error(404, "route_not_found")).client())
    worker.register("echo", boom)
    with pytest.raises(ApiError):
        worker.run()


def test_stop_before_run_sends_nothing() -> None:
    server = FakeServer()
    worker = Worker(server.client())
    worker.register("echo", boom)
    worker.stop()
    worker.run()
    assert server.requests == []


@contextmanager
def running(worker: Worker) -> Iterator[threading.Thread]:
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    yield thread
    thread.join(TIMEOUT)
    assert not thread.is_alive()


def test_stop_interrupts_the_wait() -> None:
    polled = threading.Event()
    server = FakeServer(lambda: polled.set() or httpx.Response(204))
    worker = Worker(server.client(), poll_interval=FOREVER)
    worker.register("echo", boom)
    with running(worker):
        assert polled.wait(TIMEOUT)
        worker.stop()
    assert len(server.requests) == 1


def test_stop_lets_the_current_job_finish_and_report() -> None:
    started, release = threading.Event(), threading.Event()

    def handler(_: Job) -> str:
        started.set()
        assert release.wait(TIMEOUT)
        return "done"

    server = FakeServer(ok(), ok("succeeded", result="done"))
    worker = Worker(server.client(), poll_interval=FOREVER)
    worker.register("echo", handler)
    with running(worker):
        assert started.wait(TIMEOUT)
        worker.stop()
        release.set()
    assert reports(server.sent()) == [(COMPLETE, {"result": "done"})]
    assert len(server.requests) == 2


def test_job_claimed_while_stopping_is_still_processed() -> None:
    server = FakeServer(lambda: worker.stop() or ok(), ok("succeeded", result=1))
    worker = Worker(server.client())
    worker.register("echo", lambda _: 1)
    worker.run()
    assert reports(server.sent()) == [(COMPLETE, {"result": 1})]


def test_stop_from_a_signal_handler_interrupts_the_wait() -> None:
    main = threading.get_ident()
    sender = threading.Timer(0.05, signal.pthread_kill, (main, signal.SIGINT))
    server = FakeServer(lambda: sender.start() or httpx.Response(204))
    worker = Worker(server.client(), poll_interval=TIMEOUT)
    worker.register("echo", boom)
    previous = signal.signal(signal.SIGINT, lambda *_: worker.stop())
    try:
        start = time.monotonic()
        worker.run()
        assert time.monotonic() - start < TIMEOUT
    finally:
        sender.join()
        signal.signal(signal.SIGINT, previous)
    assert len(server.requests) == 1
