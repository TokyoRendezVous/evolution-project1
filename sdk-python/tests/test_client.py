import json
import math
import pickle
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fake_server import JOB_ID, FakeServer, error, job, ok

from taskq import MISSING, ApiError, Client, TaskqError, TransportError, UsageError

CALLS: dict[str, Callable[[Client], Any]] = {
    "health": lambda c: c.health(),
    "submit": lambda c: c.submit("echo", None),
    "get": lambda c: c.get(JOB_ID),
    "claim": lambda c: c.claim(["echo"]),
    "complete": lambda c: c.complete(JOB_ID, None),
    "fail": lambda c: c.fail(JOB_ID, "boom"),
}
every_call = pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())


def test_health_ok() -> None:
    server = FakeServer(httpx.Response(200, json={"status": "ok"}))
    assert server.client().health()
    assert server.sent() == [("GET", "/healthz", None)]


def test_submit() -> None:
    payload = {"to": "ada", "text": "é😀", "n": 2**64 - 1}
    server = FakeServer(httpx.Response(201, json=job("queued", payload=payload)))
    submitted = server.client().submit("echo", payload)
    assert server.sent() == [("POST", "/v1/jobs", {"type": "echo", "payload": payload})]
    assert server.requests[0].headers["Content-Type"] == "application/json"
    assert (submitted.id, submitted.type, submitted.state) == (JOB_ID, "echo", "queued")
    assert submitted.payload == payload
    assert submitted.result is MISSING
    assert submitted.error is None


def test_submit_sends_null_payload() -> None:
    server = FakeServer(httpx.Response(201, json=job("queued")))
    server.client().submit("echo", None)
    assert server.sent()[0][2] == {"type": "echo", "payload": None}


def test_get_distinguishes_null_result_from_no_result() -> None:
    client = FakeServer(ok("succeeded", result=None), ok("running")).client()
    assert client.get(JOB_ID).result is None
    assert client.get(JOB_ID).result is MISSING


def test_get_failed_job_with_empty_error() -> None:
    found = FakeServer(ok("failed", error="")).client().get(JOB_ID)
    assert found.error == ""
    assert found.result is MISSING


@pytest.mark.parametrize("state", ["queued", "running", "succeeded", "failed"])
def test_result_and_error_are_read_only_in_their_state(state: str) -> None:
    found = FakeServer(ok(state, result=1, error="boom")).client().get(JOB_ID)
    assert found.result == (1 if state == "succeeded" else MISSING)
    assert found.error == ("boom" if state == "failed" else None)


def test_unknown_response_fields_are_ignored() -> None:
    assert FakeServer(ok(priority=3)).client().get(JOB_ID).id == JOB_ID


def test_claim() -> None:
    server = FakeServer(ok(payload=[1]))
    claimed = server.client().claim(["echo", "other"])
    assert claimed is not None and claimed.payload == [1]
    assert server.sent() == [("POST", "/v1/jobs/claim", {"types": ["echo", "other"]})]


def test_claim_returns_none_without_a_job() -> None:
    assert FakeServer(httpx.Response(204)).client().claim(["echo"]) is None


def test_complete() -> None:
    server = FakeServer(ok("succeeded", result=None))
    assert server.client().complete(JOB_ID, None).state == "succeeded"
    assert server.sent() == [("POST", f"/v1/jobs/{JOB_ID}/complete", {"result": None})]


def test_fail() -> None:
    server = FakeServer(ok("failed", error="boom"))
    assert server.client().fail(JOB_ID, "boom").error == "boom"
    assert server.sent() == [("POST", f"/v1/jobs/{JOB_ID}/fail", {"error": "boom"})]


@every_call
@pytest.mark.parametrize(("status", "code"), [(409, "invalid_state"), (503, "unavailable")])
def test_api_error_carries_status_code_and_message(
    call: Callable[[Client], Any], status: int, code: str
) -> None:
    server = FakeServer(error(status, code))
    with pytest.raises(ApiError) as caught:
        call(server.client())
    exc = caught.value
    assert (exc.status, exc.code, exc.message) == (status, code, f"about {code}")
    assert len(server.requests) == 1


def test_unknown_error_code_keeps_the_status() -> None:
    with pytest.raises(ApiError) as caught:
        FakeServer(error(429, "slow_down")).client().get(JOB_ID)
    assert (caught.value.status, caught.value.code) == (429, "slow_down")


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (414, b""),
        (500, b""),
        (502, b"<html>"),
        (503, b"[]"),
        (500, b"\xff"),
        (500, b'{"code": 1, "message": ""}'),
    ],
)
def test_error_without_contract_body(status: int, body: bytes) -> None:
    with pytest.raises(ApiError) as caught:
        FakeServer(httpx.Response(status, content=body)).client().get(JOB_ID)
    assert (caught.value.status, caught.value.code) == (status, None)
    assert caught.value.message


@every_call
@pytest.mark.parametrize("body", [b"", b"oops", b"[]", b"{}"])
def test_malformed_success_is_an_api_error(call: Callable[[Client], Any], body: bytes) -> None:
    # submit expects 201 and the others 200, so pick the one that reaches the body.
    status = 201 if call is CALLS["submit"] else 200
    with pytest.raises(ApiError, match="malformed response") as caught:
        call(FakeServer(httpx.Response(status, content=body)).client())
    assert (caught.value.status, caught.value.code) == (status, None)


@pytest.mark.parametrize(
    "body",
    [
        job(id=1),
        job("paused"),
        job("succeeded"),
        job("failed"),
        job("failed", error=None),
        job("failed", error=1),
        {k: v for k, v in job().items() if k != "payload"},
    ],
)
def test_job_that_breaks_the_contract(body: dict[str, Any]) -> None:
    with pytest.raises(ApiError, match="malformed response"):
        FakeServer(httpx.Response(200, json=body)).client().get(JOB_ID)


@every_call
@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout(""),
        httpx.WriteError("broken pipe"),
        httpx.RemoteProtocolError("disconnected"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_transport_error_is_converted_and_not_retried(
    call: Callable[[Client], Any], failure: Exception
) -> None:
    server = FakeServer(failure)
    with pytest.raises(TransportError) as caught:
        call(server.client())
    assert not isinstance(caught.value, ApiError)
    assert len(server.requests) == 1


ID_CALLS: list[Callable[[Client, str], Any]] = [
    lambda c, i: c.get(i),
    lambda c, i: c.complete(i, None),
    lambda c, i: c.fail(i, ""),
]


@pytest.mark.parametrize("call", ID_CALLS, ids=["get", "complete", "fail"])
@pytest.mark.parametrize("job_id", ["", ".", "..", "/", "a/b", "../claim", "\ud800", "a" * 70_000])
def test_unsafe_id_is_rejected_without_a_request(
    call: Callable[[Client, str], Any], job_id: str
) -> None:
    server = FakeServer()
    with pytest.raises(UsageError):
        call(server.client(), job_id)
    assert server.requests == []


@pytest.mark.parametrize(
    ("job_id", "segment"),
    [
        ("a b", "a%20b"),
        ("a?b#c", "a%3Fb%23c"),
        ("%2e%2e", "%252e%252e"),
        ("a%2Fb", "a%252Fb"),
        ("é\n", "%C3%A9%0A"),
        ("...", "..."),
    ],
)
def test_id_is_encoded_as_one_segment(job_id: str, segment: str) -> None:
    server = FakeServer(ok(), ok("succeeded", result=1), ok("failed", error=""))
    client = server.client()
    for call in ID_CALLS:
        call(client, job_id)
    prefix = f"/v1/jobs/{segment}"
    assert [path for _, path, _ in server.sent()] == [
        prefix,
        f"{prefix}/complete",
        f"{prefix}/fail",
    ]


@pytest.mark.parametrize("job_type", ["", "echo\n", "a b", "é", "a" * 65])
def test_invalid_type_is_rejected_without_a_request(job_type: str) -> None:
    server = FakeServer()
    with pytest.raises(UsageError):
        server.client().submit(job_type, None)
    with pytest.raises(UsageError):
        server.client().claim(["echo", job_type])
    assert server.requests == []


@pytest.mark.parametrize("types", [[], "echo"])
def test_claim_rejects_empty_types_and_a_bare_string(types: Any) -> None:
    server = FakeServer()
    with pytest.raises(UsageError):
        server.client().claim(types)
    assert server.requests == []


def cyclic() -> list[Any]:
    value: list[Any] = []
    value.append(value)
    return value


UNSENDABLE = [math.nan, math.inf, "\ud800", {"\udfff": 1}, {1, 2}, object(), b"x", cyclic()]


@pytest.mark.parametrize("value", UNSENDABLE, ids=lambda v: type(v).__name__)
def test_value_that_is_not_json_is_rejected_without_a_request(value: Any) -> None:
    server = FakeServer()
    with pytest.raises(UsageError):
        server.client().submit("echo", value)
    with pytest.raises(UsageError):
        server.client().complete(JOB_ID, value)
    assert server.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "",
        "localhost:8080",
        "ftp://host",
        "http://",
        "http://h:99999",
        "http://h:x",
        "http://a..b",
        f"http://{'a' * 64}.test",
        "http://xn--/",
    ],
)
def test_invalid_base_url_is_rejected(url: str) -> None:
    with pytest.raises(UsageError):
        Client(url)


@pytest.mark.parametrize("url", ["http://[::1]:8080", "http://bücher.test", "http://a_b.test."])
def test_unusual_but_valid_base_url_is_accepted(url: str) -> None:
    Client(url).close()


def test_client_can_be_shared_between_threads() -> None:
    threads = 8
    all_in_flight = threading.Barrier(threads, timeout=5.0)

    def echo(request: httpx.Request) -> httpx.Response:
        all_in_flight.wait()
        return httpx.Response(
            201, json=job("queued", payload=json.loads(request.content)["payload"])
        )

    with (
        Client("http://taskq.test", transport=httpx.MockTransport(echo)) as client,
        ThreadPoolExecutor(threads) as pool,
    ):
        jobs = pool.map(lambda n: client.submit("echo", n), range(threads * 20))
        assert [j.payload for j in jobs] == list(range(threads * 20))


@every_call
def test_closed_client_is_a_usage_error(call: Callable[[Client], Any]) -> None:
    server = FakeServer()
    client = server.client()
    client.close()
    with pytest.raises(UsageError, match="closed"):
        call(client)
    assert server.requests == []


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("ALL_PROXY", "socks5://127.0.0.1:1"),  # socksio is not a dependency.
        ("ALL_PROXY", "ftp://127.0.0.1:1"),
        ("SSL_CERT_FILE", "/does/not/exist"),
    ],
)
def test_invalid_environment_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(UsageError):
        Client()


def test_invalid_proxy_host_is_a_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", "http://a..b:1")
    with Client("http://taskq.test") as client, pytest.raises(UsageError):
        client.health()


def test_serialization_error_that_cannot_be_printed(unprintable: type[Exception]) -> None:
    class Broken(dict[str, int]):
        def items(self) -> Any:
            raise unprintable

    server = FakeServer()
    with pytest.raises(UsageError, match="Unprintable"):
        server.client().complete(JOB_ID, Broken(a=1))
    assert server.requests == []


def test_errors_share_a_base_class_and_can_be_pickled() -> None:
    assert issubclass(UsageError, TaskqError)
    assert issubclass(TransportError, TaskqError)
    copy = pickle.loads(pickle.dumps(ApiError(404, "job_not_found", "job not found")))
    assert isinstance(copy, TaskqError)
    assert str(copy) == "HTTP 404 job_not_found: job not found"
