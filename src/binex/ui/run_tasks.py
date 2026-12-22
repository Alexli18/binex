"""Workflow runs executing inside this server process, by run id (#182).

The registry is what makes "Cancel" real: it keeps a reference to every run's
task, so the task can be stopped, and tells runs of this process from runs that
belong to another one (the CLI, or this server before a restart).
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

# Longer than the engine's own grace period (orchestrator.CANCEL_GRACE_SECONDS),
# which is followed by closing connections and storing the result.
RUN_STOP_TIMEOUT_SECONDS = 10.0


class RunTasks:
    """Registry of background run tasks."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancelling: set[str] = set()

    def start(self, run_id: str, coro: Coroutine[Any, Any, None]) -> None:
        """Run *coro* in the background until it ends or is cancelled."""
        task = asyncio.create_task(coro, name=f"binex-run-{run_id}")
        self._tasks[run_id] = task

        def forget(_: asyncio.Task[None]) -> None:
            self._tasks.pop(run_id, None)
            self._cancelling.discard(run_id)

        task.add_done_callback(forget)

    def owns(self, run_id: str) -> bool:
        """True while the run is executing in this process."""
        return run_id in self._tasks

    async def cancel(self, run_id: str, timeout: float) -> bool:
        """Stop a run and wait for its cleanup; False if it did not end in time.

        A second request while the first is in progress only waits: cancelling
        the task again would interrupt the cleanup.
        """
        task = self._tasks.get(run_id)
        if task is None:
            return True
        if run_id not in self._cancelling:
            self._cancelling.add(run_id)
            task.cancel()
        done, _ = await asyncio.wait({task}, timeout=timeout)
        return bool(done)

    async def cancel_all(self, timeout: float) -> None:
        """Stop every run (server shutdown)."""
        await asyncio.gather(*(self.cancel(rid, timeout) for rid in list(self._tasks)))


run_tasks = RunTasks()  # module-level singleton, like event_bus
