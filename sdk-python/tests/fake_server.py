import json
from collections.abc import Callable
from typing import Any

import httpx

from taskq import Client

JOB_ID = "3f2b8c1d9e4a4f60b7d5a1c2e3f40516"

type Reply = httpx.Response | Exception | Callable[[], httpx.Response]


def job(state: str = "running", **fields: Any) -> dict[str, Any]:
    return {"id": JOB_ID, "type": "echo", "state": state, "payload": None} | fields


def ok(state: str = "running", **fields: Any) -> httpx.Response:
    return httpx.Response(200, json=job(state, **fields))


def error(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"code": code, "message": f"about {code}"})


class FakeServer:
    """Answers requests with scripted replies, in order, and records the requests."""

    def __init__(self, *replies: Reply) -> None:
        self._replies = list(replies)
        self.requests: list[httpx.Request] = []

    def client(self) -> Client:
        return Client("http://taskq.test", transport=httpx.MockTransport(self._handle))

    def sent(self) -> list[tuple[str, str, Any]]:
        """Method, raw path and decoded body of each request."""
        return [
            (r.method, r.url.raw_path.decode(), json.loads(r.content) if r.content else None)
            for r in self.requests
        ]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert self._replies, f"unexpected request: {request.method} {request.url}"
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else reply()
