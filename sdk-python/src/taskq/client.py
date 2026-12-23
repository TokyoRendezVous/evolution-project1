import json
import re
from collections.abc import Iterable
from types import TracebackType
from typing import Any, Self
from urllib.parse import quote

import httpx

from taskq.errors import ApiError, TransportError, UsageError, describe
from taskq.job import Job

_JOB_TYPE = re.compile(r"[A-Za-z0-9._-]{1,64}")


class Client:
    """Synchronous client for the taskq HTTP API.

    Every method raises `UsageError` if the call is invalid and was not sent, `ApiError` if the
    server answered with an error, and `TransportError` if no usable response arrived.

    Nothing is retried. After a `TransportError` from any method except `health` and `get`, the
    server may already have applied the change.

    A client can be shared between threads, because `httpx.Client` can (see
    https://www.python-httpx.org/api/#client) and the SDK adds no mutable state of its own. A
    custom `transport` must be thread-safe too. Do not close a client that other threads are
    still using.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        url = _check_base_url(base_url)
        try:
            self._http = httpx.Client(base_url=url, timeout=timeout, transport=transport)
        except (httpx.InvalidURL, ImportError, OSError, ValueError) as exc:
            # Proxy and certificate settings from the environment, such as a SOCKS proxy without
            # the package it needs, or a certificate file that does not exist.
            raise UsageError(f"invalid HTTP configuration: {exc}") from exc

    def health(self) -> bool:
        """Return True if the server reports itself healthy."""
        response = self._request("GET", "/healthz", expect=(200,))
        body = _parse_json(response)
        if not isinstance(body, dict) or "status" not in body:
            raise _malformed(response, "health has no 'status'")
        return body["status"] == "ok"

    def submit(self, job_type: str, payload: Any) -> Job:
        """Queue a job. `payload` can be any JSON value, including None."""
        check_job_type(job_type)
        body = {"type": job_type, "payload": payload}
        return _parse_job(self._request("POST", "/v1/jobs", body, expect=(201,)))

    def get(self, job_id: str) -> Job:
        """Return the job in its current state."""
        return _parse_job(self._request("GET", _job_path(job_id), expect=(200,)))

    def claim(self, types: Iterable[str]) -> Job | None:
        """Claim the oldest queued job of the given types, or return None if there is none.

        The caller must report the outcome with `complete` or `fail`: a claimed job that is never
        reported stays `running` forever.
        """
        if isinstance(types, str):
            raise UsageError("types must be a collection of job types, not a string")
        types = list(types)
        if not types:
            raise UsageError("types must not be empty")
        for job_type in types:
            check_job_type(job_type)
        response = self._request("POST", "/v1/jobs/claim", {"types": types}, expect=(200, 204))
        return None if response.status_code == 204 else _parse_job(response)

    def complete(self, job_id: str, result: Any) -> Job:
        """Report that a running job succeeded. Pass None if it has no result."""
        path = f"{_job_path(job_id)}/complete"
        return _parse_job(self._request("POST", path, {"result": result}, expect=(200,)))

    def fail(self, job_id: str, error: str) -> Job:
        """Report that a running job failed. `error` may be empty."""
        path = f"{_job_path(job_id)}/fail"
        return _parse_job(self._request("POST", path, {"error": error}, expect=(200,)))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        expect: tuple[int, ...],
    ) -> httpx.Response:
        content = None if body is None else _encode_json(body)
        headers = None if body is None else {"Content-Type": "application/json"}
        if self._http.is_closed:
            raise UsageError("client is closed")
        try:
            response = self._http.request(method, path, content=content, headers=headers)
        except (httpx.InvalidURL, UnicodeError) as exc:
            # UnicodeError: a proxy host that is not a valid name, found when resolving it.
            raise UsageError(f"invalid URL: {exc}") from exc
        except httpx.HTTPError as exc:
            raise TransportError(f"{method} {path}: {exc or type(exc).__name__}") from exc
        if response.status_code not in expect:
            raise _api_error(response)
        return response


def check_job_type(job_type: str) -> None:
    # fullmatch, because `$` would accept a trailing newline.
    if not isinstance(job_type, str) or not _JOB_TYPE.fullmatch(job_type):
        raise UsageError(f"invalid job type {job_type!r}: must match {_JOB_TYPE.pattern}")


def _check_base_url(base_url: str) -> httpx.URL:
    # httpx reports these only when a request is sent, where they look like connection errors.
    try:
        url = httpx.URL(base_url)
        host = url.host  # Decodes punycode.
        url.raw_host.decode("ascii").encode("idna")  # Resolving the name does the same.
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise UsageError(f"invalid base_url {base_url!r}: {exc}") from exc
    if url.scheme not in ("http", "https") or not host or (url.port or 0) > 65535:
        raise UsageError(f"invalid base_url {base_url!r}: expected http(s)://host[:port]")
    return url


def _job_path(job_id: str) -> str:
    # httpx resolves `.` and `..`, which would send the request to another endpoint.
    if job_id in ("", ".", "..") or "/" in job_id:
        raise UsageError(f"invalid job id {job_id!r}")
    try:
        return f"/v1/jobs/{quote(job_id, safe='')}"
    except UnicodeEncodeError as exc:
        raise UsageError(f"invalid job id {job_id!r}: {exc}") from exc


def _encode_json(body: dict[str, Any]) -> bytes:
    try:
        # Without ensure_ascii, encoding rejects unpaired surrogates like the server does.
        text = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return text.encode("utf-8")
    except Exception as exc:  # Serializing can run code of the caller's own classes.
        raise UsageError(f"value cannot be sent as JSON: {describe(exc)}") from exc


def _parse_json(response: httpx.Response) -> Any:
    try:
        return json.loads(response.content)
    except (ValueError, RecursionError) as exc:
        raise _malformed(response, "body is not valid JSON") from exc


def _parse_job(response: httpx.Response) -> Job:
    body = _parse_json(response)
    try:
        return Job._from_json(body)
    except ValueError as exc:
        raise _malformed(response, str(exc)) from exc


def _malformed(response: httpx.Response, reason: str) -> ApiError:
    return ApiError(response.status_code, None, f"malformed response: {reason}")


def _api_error(response: httpx.Response) -> ApiError:
    try:
        body = json.loads(response.content)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        body = {}
    code, message = body.get("code"), body.get("message")
    return ApiError(
        response.status_code,
        code if isinstance(code, str) else None,
        message
        if isinstance(message, str) and message
        else response.reason_phrase or "unexpected response",
    )
