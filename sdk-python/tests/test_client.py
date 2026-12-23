import httpx
import pytest

from taskq import Client


def make_client(status: int, body: dict) -> Client:
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    return Client(transport=transport)


def test_health_ok() -> None:
    with make_client(200, {"status": "ok"}) as client:
        assert client.health()


def test_health_raises_on_server_error() -> None:
    with make_client(500, {}) as client, pytest.raises(httpx.HTTPStatusError):
        client.health()
