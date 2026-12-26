"""Progress reporting and heartbeat timeouts for long-running nodes.

An LLM node streams tokens, so it's visibly alive. A ``local://`` node running
Whisper on a two-hour audio track is silent for thirty minutes — and the default
deadline kills it. A node that *reports progress* is alive; the timeout should
apply to silence, not total duration. See issue #78.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

CANCEL_WAIT_S = 1.0


class ProgressReporter:
    """Handed to a node's handler as ``report_progress(fraction, message)``.

    Each call refreshes the heartbeat (so the watchdog knows the node is alive)
    and forwards a progress event to the runtime for the UI / trace.
    """

    def __init__(
        self,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> None:
        self._on_progress = on_progress
        self.last_beat: float = time.monotonic()  # may be reported from a thread

    def report(self, fraction: float, message: str = "") -> None:
        """Report progress: fraction in [0, 1] plus an optional status message."""
        self.last_beat = time.monotonic()
        if self._on_progress is not None:
            self._on_progress(max(0.0, min(1.0, fraction)), message)


class HeartbeatTimeoutError(TimeoutError):
    """Raised when a node produces no progress within its heartbeat window."""


async def _cancel(task: asyncio.Future[Any]) -> None:
    """Cancel *task* and give it a moment to unwind, but do not hang on it."""
    task.cancel()
    await asyncio.wait({task}, timeout=CANCEL_WAIT_S)


async def run_with_heartbeat(
    coro: asyncio.Future[Any] | asyncio.Task[Any],
    reporter: ProgressReporter,
    *,
    heartbeat_timeout_s: float,
    deadline_s: float | None = None,
) -> Any:
    """Await ``coro``, cancelling it if it goes silent for too long.

    The node is considered hung when no progress has been reported for
    ``heartbeat_timeout_s``. ``deadline_s`` is a hard limit of the total duration.
    An error of the node itself, also a ``TimeoutError``, is raised as it is.
    """
    task = asyncio.ensure_future(coro)
    deadline = (time.monotonic() + deadline_s) if deadline_s else None
    try:
        while True:
            silent_at = reporter.last_beat + heartbeat_timeout_s
            wake = silent_at if deadline is None else min(silent_at, deadline)
            done, _ = await asyncio.wait({task}, timeout=max(0.0, wake - time.monotonic()))
            if done:
                return task.result()
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                await _cancel(task)
                raise TimeoutError("deadline exceeded")
            if now >= reporter.last_beat + heartbeat_timeout_s:
                await _cancel(task)
                raise HeartbeatTimeoutError(f"no progress for {heartbeat_timeout_s:g}s")
    except asyncio.CancelledError:
        # asyncio.wait leaves the node running, but a cancelled run must stop it (#182)
        await _cancel(task)
        raise
