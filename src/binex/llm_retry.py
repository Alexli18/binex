"""Transient-failure classification and the retry loop for LiteLLM calls.

Shared by :class:`binex.adapters.llm.LLMAdapter` and the eval judges. litellm is
imported lazily to keep CLI startup fast.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

logger = logging.getLogger(__name__)

MAX_RETRY_AFTER = 60.0  # seconds; a longer server-requested wait is cut to this


def fallback_reason(exc: Exception) -> str | None:
    """Classify an exception as a fallback trigger, or None if not retriable.

    Fallback fires on infrastructure/availability failures only — never on a
    successful-but-bad response (that's repair territory, #65).
    """
    import litellm

    from binex.llm_runtime import quiet_litellm
    quiet_litellm()

    reasons = [
        ("RateLimitError", "rate_limited"),
        ("Timeout", "timeout"),
        ("APIConnectionError", "connection_error"),
        ("InternalServerError", "server_error"),
        ("ServiceUnavailableError", "server_error"),
        ("NotFoundError", "model_not_found"),
        ("AuthenticationError", "auth_error"),
    ]
    for cls_name, reason in reasons:
        exc_type = getattr(litellm, cls_name, None)
        if exc_type is not None and isinstance(exc, exc_type):
            return reason
    status = getattr(exc, "status_code", None)
    if status == 429:
        return "rate_limited"
    if status == 401:
        return "auth_error"
    if isinstance(status, int) and 500 <= status < 600:
        return "server_error"
    return None


_TRANSIENT_REASONS = frozenset({
    "rate_limited", "timeout", "connection_error", "server_error",
})


def is_transient(exc: Exception) -> bool:
    """True for failures worth retrying against the *same* model.

    Rate limits, timeouts, dropped connections and 5xx can succeed on a retry.
    A bad request, bad credentials or an unknown model fail identically every
    time — retrying them only burns seconds (and, for some providers, money).
    """
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    return fallback_reason(exc) in _TRANSIENT_REASONS


def retry_after_seconds(exc: Exception) -> float | None:
    """The server's ``Retry-After`` in seconds (at most 60), or None.

    Depending on the provider, LiteLLM keeps the headers on ``exc.response`` or
    on ``exc.litellm_response_headers``. The value is seconds or an HTTP date.
    """
    sources = (
        getattr(getattr(exc, "response", None), "headers", None),
        getattr(exc, "litellm_response_headers", None),
    )
    for headers in sources:
        if headers is None or not hasattr(headers, "items"):
            continue
        raw = next((v for k, v in headers.items() if str(k).lower() == "retry-after"), None)
        if raw is None:
            continue
        try:
            seconds = float(raw)
        except ValueError:
            try:
                when = parsedate_to_datetime(raw)
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
        if seconds != seconds:  # NaN
            continue
        return min(max(0.0, seconds), MAX_RETRY_AFTER)
    return None


def no_sdk_retry(model: str, api_base: str | None) -> dict[str, Any]:
    """Arguments that switch off the retries of the provider's SDK client.

    Otherwise each attempt of :func:`call_with_retry` is up to three requests,
    unseen by our retry count and by the judges' ``rpm``. LiteLLM drops
    ``max_retries`` for OpenAI-compatible providers that do not declare it
    (nvidia_nim) unless it is explicitly allowed. Elsewhere (anthropic, ollama)
    allowing it would put it in the request body.
    """
    import litellm
    from litellm.exceptions import BadRequestError

    from binex.llm_runtime import quiet_litellm
    quiet_litellm()

    kwargs: dict[str, Any] = {"max_retries": 0}
    try:
        provider = litellm.get_llm_provider(model, api_base=api_base)[1]
    except BadRequestError:  # unknown provider: the call reports it
        return kwargs
    if provider in getattr(litellm, "openai_compatible_providers", ()):
        kwargs["allowed_openai_params"] = ["max_retries"]
    return kwargs


async def judge_completion(**kwargs: Any) -> Any:
    """``litellm.acompletion``, without ``temperature=0`` where it is refused (#176).

    Judges ask for 0 to answer as steadily as they can. Some models do not take
    it (gpt-5, the o-series, gemini-3.5-flash-lite), and LiteLLM refuses the call
    before sending anything. Any other temperature was chosen by the user, so
    its refusal is an error, not something to drop.
    """
    import litellm
    from litellm.exceptions import UnsupportedParamsError

    from binex.llm_runtime import quiet_litellm
    quiet_litellm()

    try:
        return await litellm.acompletion(**kwargs)
    except UnsupportedParamsError as exc:
        if kwargs.get("temperature") != 0:
            raise
        logger.info("Judge '%s' is called without temperature: %s", kwargs.get("model"), exc)
        kwargs.pop("temperature")
        return await litellm.acompletion(**kwargs)


async def call_with_retry(
    call: Callable[[], Awaitable[Any]],
    *,
    attempts: int,
    backoff: float,
    label: str = "LLM call",
    on_retry: Callable[[], None] | None = None,
) -> Any:
    """Await ``call()``, retrying transient failures up to ``attempts`` in total.

    The wait is the server's ``Retry-After`` when it sent one, otherwise
    ``backoff`` seconds, doubling each attempt. ``on_retry`` runs before each
    retry. The last failure is re-raised. ``call`` must not retry by itself:
    see :func:`no_sdk_retry`.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except Exception as exc:
            if attempt == attempts or not is_transient(exc):
                raise
            requested = retry_after_seconds(exc)
            wait = backoff * (2 ** (attempt - 1)) if requested is None else requested
            logger.warning(
                "%s failed (attempt %d/%d): %s. Retrying in %gs...",
                label, attempt, attempts, exc, wait,
            )
            await asyncio.sleep(wait)
            if on_retry is not None:
                on_retry()
    raise ValueError("attempts must be >= 1")


__all__ = [
    "MAX_RETRY_AFTER",
    "call_with_retry",
    "fallback_reason",
    "is_transient",
    "judge_completion",
    "no_sdk_retry",
    "retry_after_seconds",
]
