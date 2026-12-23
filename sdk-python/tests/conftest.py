import pytest


class Unprintable(Exception):
    def __str__(self) -> str:
        raise RuntimeError


@pytest.fixture
def unprintable() -> type[Exception]:
    """An exception type whose message cannot be read."""
    return Unprintable
