"""The model call behind both eval judges (#171).

One path for the node ``judge:`` assertion and the suite ``llm_judge``: budget
reservation, requests-per-minute throttle, retry, check of the reply, spend.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING, Any

from binex.llm_retry import call_with_retry
from binex.models.judge_options import JudgeOptions

if TYPE_CHECKING:
    from binex.eval.judge_ledger import JudgeLedger

RETRY_BACKOFF = 2.0  # seconds, doubles each attempt; Retry-After wins


class JudgeSkippedError(RuntimeError):
    """The judge was not called: the call would exceed the workflow budget."""


class JudgeReplyError(RuntimeError):
    """The model replied, but with no text or with text that was cut off."""


class RateThrottle:
    """Spaces the starts of calls to one key evenly, ``60 / rpm`` seconds apart."""

    def __init__(self) -> None:
        self._next: dict[tuple[str, str | None], float] = {}
        self._lock = threading.Lock()  # judges may run in several event loops

    def claim(self, key: tuple[str, str | None], rpm: float) -> float:
        """Take the next free slot; returns the seconds to wait for it."""
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(key, now))
            self._next[key] = slot + 60.0 / rpm
            return slot - now

    async def wait(self, key: tuple[str, str | None], rpm: float) -> None:
        delay = self.claim(key, rpm)
        if delay > 0:
            await asyncio.sleep(delay)


_throttle = RateThrottle()  # process-wide: a provider's limit is not per run


def _no_sdk_retry(model: str, api_base: str | None) -> dict[str, Any]:
    """Arguments that switch off the retries of the provider's SDK client.

    Otherwise each of our attempts is up to three requests, unseen by ``rpm``
    and the retry count. LiteLLM drops ``max_retries`` for OpenAI-compatible
    providers that do not declare it (nvidia_nim) unless it is explicitly
    allowed. Elsewhere (anthropic, ollama) allowing it would put it in the
    request body.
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


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _reply_text(response: Any) -> str:
    """The reply's text; raises when it is missing or cut off."""
    choice = _get(response, "choices")[0]
    content = _get(_get(choice, "message"), "content")
    finish = _get(choice, "finish_reason")
    if finish == "length":
        raise JudgeReplyError(
            "empty_or_truncated_reply: the judge hit its token limit "
            "(finish_reason: length); raise max_tokens in the judge options"
        )
    if not isinstance(content, str) or not content.strip():
        raise JudgeReplyError(
            "empty_or_truncated_reply: the judge returned no text "
            f"(finish_reason: {finish or 'unknown'})"
        )
    return content


async def call_judge(
    model: str,
    system: str,
    user: str,
    *,
    options: JudgeOptions | None = None,
    ledger: JudgeLedger | None = None,
    task_id: str = "judge",
) -> str:
    """Ask the judge model and return its reply text.

    Raises :class:`JudgeSkippedError` (over budget), :class:`JudgeReplyError`
    (empty or truncated reply) or the provider's error once retries are spent.
    """
    import litellm

    from binex.llm_runtime import quiet_litellm
    quiet_litellm()

    opts = options or JudgeOptions()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        **opts.call_kwargs(),
        **_no_sdk_retry(model, opts.api_base),
    }

    async def attempt() -> Any:
        if opts.rpm is not None:
            await _throttle.wait((model, opts.api_base), opts.rpm)
        return await litellm.acompletion(**kwargs)

    reservation = await ledger.reserve(model, system + user, opts) if ledger else None
    if reservation is not None and not reservation.allowed:
        raise JudgeSkippedError(reservation.reason)
    response = None
    try:
        response = await call_with_retry(
            attempt, attempts=opts.max_attempts, backoff=RETRY_BACKOFF,
            label=f"judge call ({model})", honor_retry_after=True,
            on_retry=ledger.count_retry if ledger else None,
        )
    finally:
        if ledger is not None and reservation is not None:
            await ledger.settle(reservation, task_id=task_id, model=model, response=response)
    return _reply_text(response)


__all__ = [
    "JudgeReplyError",
    "JudgeSkippedError",
    "RateThrottle",
    "call_judge",
]
