"""Scheduler engine — asyncio loop, tick, directory scanning, workflow execution."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import signal
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from croniter import croniter  # type: ignore[import-untyped]

from binex.models.execution import RunSummary
from binex.scheduler.models import ScheduledWorkflow, SchedulerState
from binex.scheduler.state import load_state, record_run, record_skip, save_state
from binex.tools.project_files import in_output_folder
from binex.workflow_spec.discovery import is_excluded

logger = logging.getLogger(__name__)

_RESCAN_INTERVAL = 60  # seconds
_DEFAULT_POLL = 60  # seconds


def read_scheduled(path: Path) -> ScheduledWorkflow | None:
    """The workflow in *path* if it has a valid schedule, else None."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("Skipping unreadable file: %s", path)
        return None
    if not isinstance(data, dict):
        return None
    schedule = data.get("schedule")
    if not schedule or not isinstance(schedule, str):
        return None
    if not croniter.is_valid(schedule):
        logger.warning("Invalid cron in %s: %r", path, schedule)
        return None
    next_run = datetime.fromtimestamp(
        croniter(schedule, datetime.now(UTC)).get_next(), tz=UTC,
    )
    return ScheduledWorkflow(
        name=str(data.get("name", path.stem)), path=str(path),
        schedule=schedule, next_run=next_run,
    )


def scan_directory(directory: Path) -> list[ScheduledWorkflow]:
    """Recursively scan directory for workflow files with a schedule field.

    Not in the output folder: what a model writes there must not start by itself.
    """
    return [
        found
        for pattern in ("*.yaml", "*.yml")
        for path in directory.rglob(pattern)
        if not is_excluded(path.relative_to(directory)) and not in_output_folder(path)
        and (found := read_scheduled(path)) is not None
    ]


def collect_workflows(
    directory: Path | None, registered: list[str],
) -> list[ScheduledWorkflow]:
    """Workflows of *directory* and the *registered* files, each file once."""
    found = {wf.path: wf for wf in scan_directory(directory)} if directory else {}
    for name in registered:
        if name in found or not Path(name).exists():
            continue
        wf = read_scheduled(Path(name))
        if wf is not None:
            found[name] = wf
    return list(found.values())


class SchedulerEngine:
    """Core scheduler — asyncio loop that ticks, executes due workflows, rescans."""

    def __init__(
        self,
        workflows: list[ScheduledWorkflow],
        state: SchedulerState,
        state_path: Path | None = None,
        scan_dir: Path | None = None,
    ) -> None:
        self.workflows = list(workflows)
        self.state = state
        self._state_path = state_path
        self._scan_dir = scan_dir
        self._running_tasks: dict[str, asyncio.Task[Any]] = {}
        self._stop = asyncio.Event()
        self._last_rescan = time.monotonic()

    async def run_loop(self) -> None:
        """Main scheduler loop — tick, sleep, repeat."""
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGINT, self._request_shutdown)
        loop.add_signal_handler(signal.SIGTERM, self._request_shutdown)

        logger.info("Scheduler started with %d workflow(s)", len(self.workflows))
        for wf in self.workflows:
            logger.info("  %s [%s] next: %s", wf.name, wf.schedule, wf.next_run)

        try:
            while not self._stop.is_set():
                self._cleanup_finished_tasks()
                await self._tick()
                await self._maybe_rescan()
                sleep_secs = min(self._seconds_to_next_run(), _DEFAULT_POLL)
                sleep_secs = max(sleep_secs, 1)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=sleep_secs)
        finally:
            await self._wait_for_running()
            self._save_state()

    def _save_state(self) -> None:
        """Store the history; the registered files belong to `scheduler add/remove`."""
        if not self._state_path:
            return
        try:
            self.state.registered = load_state(self._state_path).registered
            save_state(self.state, self._state_path)
        except (OSError, ValueError) as exc:
            logger.error("Could not store the scheduler state: %s", exc)

    async def _tick(self) -> None:
        """Check each workflow and execute or skip if due."""
        now = datetime.now(UTC)
        for wf in self.workflows:
            if wf.next_run > now:
                continue
            if wf.path in self._running_tasks:
                logger.warning("Skipping %s — previous run still in progress", wf.name)
                record_skip(self.state, wf.name, "previous_still_running")
                self._save_state()
                wf.advance_next_run()
                continue
            await self._execute_workflow(wf)

    async def _execute_workflow(self, wf: ScheduledWorkflow) -> None:
        """Launch workflow execution as a background task."""
        logger.info("Executing workflow: %s", wf.name)
        task = asyncio.create_task(self._run_workflow(wf))
        self._running_tasks[wf.path] = task
        wf.advance_next_run()

    async def _run_workflow(self, wf: ScheduledWorkflow) -> None:
        """Actually run the workflow and record result."""
        start = time.monotonic()
        # The id names a directory; two files may have the same workflow name
        slug = re.sub(r"[^\w-]+", "-", wf.name)
        run_id = f"sched-{slug}-{int(time.time())}-{uuid.uuid4().hex[:4]}"
        status, cost = "failed", None
        try:
            result = await self._run_file(wf.path, run_id)
            cost = result.total_cost
            if result.status == "completed":
                status = "completed"
            logger.info("Workflow %s %s", wf.name, result.status)
        except Exception as exc:
            logger.error("Workflow %s failed: %s", wf.name, exc)
        finally:
            record_run(
                self.state, wf.name, run_id, status, time.monotonic() - start, cost,
            )
            self._save_state()

    @staticmethod
    async def _run_file(path: str, run_id: str) -> RunSummary:
        """Run a workflow file the way `binex run` does, without a terminal."""
        from binex.cli import get_stores
        from binex.cli.adapter_registry import register_workflow_adapters
        from binex.plugins import PluginRegistry
        from binex.runtime.orchestrator import Orchestrator
        from binex.workflow_spec.loader import load_workflow

        spec = load_workflow(path)
        execution_store, artifact_store = get_stores()
        try:
            orchestrator = Orchestrator(
                artifact_store=artifact_store,
                execution_store=execution_store,
                interactive=False,
            )
            plugins = PluginRegistry()
            plugins.discover()
            register_workflow_adapters(
                orchestrator.dispatcher, spec, plugin_registry=plugins,
            )
            return await orchestrator.run_workflow(spec, run_id=run_id)
        finally:
            await execution_store.close()

    def _cleanup_finished_tasks(self) -> None:
        """Remove completed tasks from the running set."""
        finished = [name for name, task in self._running_tasks.items() if task.done()]
        for name in finished:
            del self._running_tasks[name]

    async def _maybe_rescan(self) -> None:
        """Pick up new, changed and deleted workflow files once a minute."""
        if not self._scan_dir:
            return
        if time.monotonic() - self._last_rescan < _RESCAN_INTERVAL:
            return
        self._last_rescan = time.monotonic()
        registered = (
            load_state(self._state_path).registered if self._state_path
            else self.state.registered
        )
        current = {
            wf.path: wf for wf in await asyncio.to_thread(
                collect_workflows, self._scan_dir, registered,
            )
        }
        for wf in self.workflows:
            found = current.get(wf.path)
            if found is None:
                logger.info("No longer scheduled: %s", wf.name)
            elif found.schedule == wf.schedule:
                found.next_run = wf.next_run  # it may be due right now
            else:
                logger.info("New schedule of %s: [%s]", found.name, found.schedule)
        for path in current.keys() - {wf.path for wf in self.workflows}:
            logger.info("Discovered new workflow: %s", current[path].name)
        self.workflows = list(current.values())

    def _seconds_to_next_run(self) -> float:
        """Return seconds until the next workflow is due."""
        if not self.workflows:
            return _DEFAULT_POLL
        now = datetime.now(UTC)
        min_delta = min((wf.next_run - now).total_seconds() for wf in self.workflows)
        return max(min_delta, 0)

    def _request_shutdown(self) -> None:
        """Stop after the running workflows; asked again, cancel them too."""
        if self._stop.is_set():
            logger.info("Cancelling the running workflows...")
            for task in self._running_tasks.values():
                task.cancel()
            return
        logger.info("Shutdown requested — finishing in-progress workflows...")
        self._stop.set()

    async def _wait_for_running(self) -> None:
        """Wait for all currently running workflow tasks to complete."""
        if self._running_tasks:
            logger.info("Waiting for %d running workflow(s)...", len(self._running_tasks))
            await asyncio.gather(*self._running_tasks.values(), return_exceptions=True)


__all__ = ["SchedulerEngine", "scan_directory"]
