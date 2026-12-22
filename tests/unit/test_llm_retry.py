"""Shared retry helper: Retry-After parsing and the retry loop (#171)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from binex import llm_retry
from binex.llm_retry import call_with_retry, retry_after_seconds


class _HttpError(Exception):
    def __init__(self, status: int, *, response=None, litellm_headers=None) -> None:
        super().__init__(f"http {status}")
        self.status_code = status
        self.response = response
        self.litellm_response_headers = litellm_headers


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(llm_retry.asyncio, "sleep", fake_sleep)
    return waited


@pytest.mark.parametrize("value, expected", [
    ("7", 7.0), ("0", 0.0), ("3600", 60.0), ("-5", 0.0), ("soon", None), ("nan", None),
])
def test_retry_after_values(value: str, expected: float | None) -> None:
    exc = _HttpError(429, response=SimpleNamespace(headers={"Retry-After": value}))
    assert retry_after_seconds(exc) == expected


def test_retry_after_http_date() -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    seconds = retry_after_seconds(_HttpError(429, litellm_headers={"retry-after": when}))
    assert seconds is not None and 25 <= seconds <= 30


def test_retry_after_falls_back_to_litellm_headers() -> None:
    exc = _HttpError(
        429, response=SimpleNamespace(headers={}), litellm_headers={"retry-after": "4"},
    )
    assert retry_after_seconds(exc) == 4.0
    assert retry_after_seconds(ConnectionError("down")) is None


async def test_backoff_doubles_and_last_error_is_raised(sleeps: list[float]) -> None:
    call = AsyncMock(side_effect=[_HttpError(500), _HttpError(503), _HttpError(429)])
    retries: list[int] = []
    with pytest.raises(_HttpError, match="429"):
        await call_with_retry(call, attempts=3, backoff=2, on_retry=lambda: retries.append(1))
    assert sleeps == [2, 4]
    assert call.await_count == 3 and len(retries) == 2


async def test_retry_after_is_used_only_when_asked(sleeps: list[float]) -> None:
    exc = _HttpError(429, litellm_headers={"retry-after": "9"})
    await call_with_retry(AsyncMock(side_effect=[exc, "ok"]), attempts=2, backoff=2)
    await call_with_retry(
        AsyncMock(side_effect=[exc, "ok"]), attempts=2, backoff=2, honor_retry_after=True,
    )
    assert sleeps == [2, 9]


async def test_non_transient_is_not_retried(sleeps: list[float]) -> None:
    call = AsyncMock(side_effect=_HttpError(400))
    with pytest.raises(_HttpError):
        await call_with_retry(call, attempts=5, backoff=2)
    assert call.await_count == 1 and sleeps == []
