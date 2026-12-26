"""OpenRouter's public model list as a price and capability source (#159, #158).

litellm's price map knows only a handful of ``openrouter/*`` models, so pre-call
estimates (the judge budget check, ``--semantic``, ``eval calibrate``) treated
almost every OpenRouter model as unpriced. OpenRouter publishes prices and
supported parameters for every model at ``GET /api/v1/models``; no key and no
user data are sent.

- The list is fetched on first use (5 s timeout) and cached for 24 h in
  ``<store>/cache/openrouter-models.json``, written atomically.
- If the fetch fails, a stale cache is still used. With no cache at all, the
  model stays unpriced, as before.
- ``BINEX_PRICING_OFFLINE=1`` disables the request; a cached copy is still used.

The fetch is blocking I/O: callers inside a coroutine go through
``asyncio.to_thread``. Nothing heavy is imported at module level, because the
CLI loads this module at startup.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
TTL_SECONDS = 24 * 60 * 60
FETCH_TIMEOUT_S = 5.0
_PREFIX = "openrouter/"

# Reasoning models spend thousands of tokens before answering: a live judge call
# used 3,310-3,915 completion tokens where the estimate assumed 80-160 (#158).
REASONING_COMPLETION_TOKENS = 4096

_memo: dict[str, dict[str, Any]] | None = None


def cache_path() -> Path:
    from binex.settings import Settings

    return Path(Settings().store_path) / "cache" / "openrouter-models.json"


def clear_memo() -> None:
    """Forget the in-process copy (tests; a long-lived process after 24 h)."""
    global _memo
    _memo = None


def _offline() -> bool:
    return os.environ.get("BINEX_PRICING_OFFLINE", "").strip().lower() in ("1", "true", "yes")


def _read_cache(path: Path) -> tuple[float, list[dict[str, Any]]] | None:
    try:
        data = json.loads(path.read_text())
        return float(data["fetched_at"]), list(data["data"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _fetch() -> list[dict[str, Any]]:
    import httpx

    response = httpx.get(OPENROUTER_MODELS_URL, timeout=FETCH_TIMEOUT_S)
    response.raise_for_status()
    data = response.json()["data"]
    if not isinstance(data, list):
        raise ValueError("unexpected OpenRouter models payload")
    return data


_KEEP = ("id", "pricing", "supported_parameters")


def _write_cache(path: Path, models: list[dict[str, Any]]) -> None:
    # Only what pricing and the reasoning check need (the full list is ~1 MB).
    slim = [{k: m[k] for k in _KEEP if k in m} for m in models if isinstance(m, dict)]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"fetched_at": time.time(), "data": slim}))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _catalog() -> dict[str, dict[str, Any]]:
    """id -> model entry; fetched, cached or empty — never raises."""
    global _memo
    if _memo is not None:
        return _memo
    path = cache_path()
    cached = _read_cache(path)
    models: list[dict[str, Any]] = cached[1] if cached else []
    fresh = cached is not None and time.time() - cached[0] < TTL_SECONDS
    if not fresh and not _offline():
        try:
            models = _fetch()
            _write_cache(path, models)
        except Exception as exc:  # noqa: BLE001 — pricing must never break a run
            logger.warning(
                "could not fetch the OpenRouter model list (%s); %s", exc,
                "using a cached copy" if cached else "OpenRouter models stay unpriced",
            )
    _memo = {m["id"]: m for m in models if isinstance(m, dict) and "id" in m}
    return _memo


def _entry(model: str) -> dict[str, Any] | None:
    if not model.startswith(_PREFIX):
        return None
    return _catalog().get(model[len(_PREFIX):])


def catalog_price(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """Cost from OpenRouter's published per-token prices, or None if unknown."""
    entry = _entry(model)
    if entry is None:
        return None
    try:
        prompt = float(entry["pricing"]["prompt"])
        completion = float(entry["pricing"]["completion"])
        if prompt < 0 or completion < 0:
            return None  # a router: the price depends on the model it picks
        return prompt * prompt_tokens + completion * completion_tokens
    except (KeyError, TypeError, ValueError):
        return None


def is_reasoning_model(model: str) -> bool:
    """True when litellm or OpenRouter's catalog marks the model as reasoning."""
    entry = _entry(model)
    if entry is not None:
        params = entry.get("supported_parameters") or []
        return "reasoning" in params or "include_reasoning" in params
    try:
        import litellm

        from binex.llm_runtime import quiet_litellm

        quiet_litellm()
        return bool(litellm.supports_reasoning(model=model))
    except Exception:  # noqa: BLE001 — unknown model: assume not reasoning
        return False


def expected_completion_tokens(model: str, default: int) -> int:
    """Completion tokens to budget for one call: generous for reasoning models."""
    return REASONING_COMPLETION_TOKENS if is_reasoning_model(model) else default


__all__ = [
    "OPENROUTER_MODELS_URL",
    "REASONING_COMPLETION_TOKENS",
    "TTL_SECONDS",
    "cache_path",
    "catalog_price",
    "clear_memo",
    "expected_completion_tokens",
    "is_reasoning_model",
]
