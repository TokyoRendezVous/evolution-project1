class TaskqError(Exception):
    """Base class of every error the SDK raises on purpose."""


class UsageError(TaskqError, ValueError):
    """The call or the configuration is invalid. Nothing was sent to the server."""


class TransportError(TaskqError):
    """No usable response arrived: connection failure, timeout or broken HTTP.

    If the request was a POST, the server may or may not have applied it.
    """


class ApiError(TaskqError):
    """The server answered, but not with the success the contract describes.

    `code` is the server's error code, or None if the response had none, as with an empty or
    non-JSON body. Newer servers may send codes this SDK does not know: fall back to `status`.

    A success status with a body that breaks the contract is also reported this way.
    """

    def __init__(self, status: int, code: str | None, message: str) -> None:
        super().__init__(status, code, message)
        self.status = status
        self.code = code
        self.message = message

    def __str__(self) -> str:
        label = f"HTTP {self.status}" if self.code is None else f"HTTP {self.status} {self.code}"
        return f"{label}: {self.message}"


def describe(exc: BaseException) -> str:
    """Return the type and message of any exception, even one whose `__str__` raises."""
    name = type(exc).__name__
    try:
        text = str(exc)
    except Exception:
        return name
    return f"{name}: {text}" if text else name
