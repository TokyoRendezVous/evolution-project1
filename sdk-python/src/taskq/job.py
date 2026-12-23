from dataclasses import dataclass
from enum import Enum
from typing import Any, Final, Literal, Self, get_args

type JobState = Literal["queued", "running", "succeeded", "failed"]

_STATES: Final = get_args(JobState.__value__)


class Missing(Enum):
    """Type of `MISSING`, which marks a result that does not exist."""

    MISSING = "MISSING"

    def __bool__(self) -> Literal[False]:
        return False

    def __repr__(self) -> str:
        return self.value


MISSING: Final = Missing.MISSING


@dataclass(frozen=True, slots=True)
class Job:
    """A job as the server described it. It does not update itself.

    `result` is `MISSING` unless the job succeeded; None means the worker reported `null`.
    `error` is None unless the job failed, and may be an empty string if it did.
    """

    id: str
    type: str
    state: JobState
    payload: Any
    result: Any | Missing = MISSING
    error: str | None = None

    @classmethod
    def _from_json(cls, body: Any) -> Self:
        """Build a job from a response body, ignoring fields that are unknown or not for its state.

        Raise ValueError if the body breaks the contract.
        """
        if not isinstance(body, dict):
            raise ValueError("job is not an object")
        for field in ("id", "type"):
            if not isinstance(body.get(field), str):
                raise ValueError(f"job has no valid {field!r}")
        state = body.get("state")
        if state not in _STATES:
            raise ValueError("job has no valid 'state'")
        if "payload" not in body:
            raise ValueError("job has no 'payload'")
        if state == "succeeded" and "result" not in body:
            raise ValueError("succeeded job has no 'result'")
        if state == "failed" and not isinstance(body.get("error"), str):
            raise ValueError("failed job has no valid 'error'")
        return cls(
            id=body["id"],
            type=body["type"],
            state=state,
            payload=body["payload"],
            result=body["result"] if state == "succeeded" else MISSING,
            error=body["error"] if state == "failed" else None,
        )
