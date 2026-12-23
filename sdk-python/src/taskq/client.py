from types import TracebackType
from typing import Self

import httpx


class Client:
    """Synchronous client for the taskq HTTP API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def health(self) -> bool:
        """Return True if the server reports itself healthy."""
        response = self._http.get("/healthz")
        response.raise_for_status()
        return response.json()["status"] == "ok"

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
