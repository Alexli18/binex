"""Judge calibrations started from the web UI (#201).

They run in this server process, not in the request, so they go on when the page
is closed or reloaded. The registry is in memory: what lasts is the report.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from binex.eval.calibration import (
    CalibrationItem,
    CalibrationSet,
    CalibrationVerdict,
    build_report,
    judged_items,
    run_calibration,
    stored_report,
)

logger = logging.getLogger(__name__)

KEEP_FINISHED = 20


@dataclass
class CalibrationJob:
    file: str
    split: str
    name: str
    model: str
    total: int
    id: str = field(default_factory=lambda: f"caljob_{uuid.uuid4().hex[:12]}")
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    status: Literal["running", "stopping", "completed", "stopped", "failed"] = "running"
    judged: int = 0
    error: str | None = None
    report_id: str | None = None

    @property
    def active(self) -> bool:
        return self.status in ("running", "stopping")


class CalibrationJobs:
    """Registry of calibration jobs, newest last."""

    def __init__(self) -> None:
        self._jobs: dict[str, CalibrationJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stops: dict[str, asyncio.Event] = {}

    def newest_first(self) -> list[CalibrationJob]:
        """All known jobs."""
        return [*reversed(self._jobs.values())]

    def get(self, job_id: str) -> CalibrationJob | None:
        return self._jobs.get(job_id)

    def running(self, file: str, split: str) -> CalibrationJob | None:
        """The active job for this file and split, if there is one."""
        return next(
            (j for j in self._jobs.values() if j.active and (j.file, j.split) == (file, split)),
            None,
        )

    def start(
        self, cal: CalibrationSet, items: list[CalibrationItem], *,
        file: str, path: Path, split: str, digest: str, open_store: Callable[[], Any],
    ) -> CalibrationJob:
        """Judge *items* in the background; the report is stored at the end."""
        job = CalibrationJob(file, split, cal.name, cal.model, len(items))
        self._jobs[job.id] = job
        self._stops[job.id] = stop = asyncio.Event()

        async def save(verdicts: list[CalibrationVerdict], spend: dict[str, Any]) -> str:
            report = build_report(cal, split, verdicts, spend, planned=len(items))
            store = open_store()
            try:
                return str(await store.save_calibration_report(
                    stored_report(cal, report, path=path, digest=digest),
                    judged_items(items, verdicts),
                ))
            finally:
                await store.close()

        def count(_: CalibrationVerdict) -> None:
            job.judged += 1

        async def run() -> None:
            try:
                verdicts, spend = await run_calibration(cal, items, on_verdict=count, stop=stop)
                if verdicts:
                    job.report_id = await save(verdicts, spend)
                job.status = "completed" if len(verdicts) == len(items) else "stopped"
            except asyncio.CancelledError:
                job.status = "stopped"
                raise
            except Exception as exc:  # noqa: BLE001 — shown on the page
                logger.exception("Calibration job %s failed", job.id)
                job.status = "failed"
                job.error = f"{exc} ({job.judged} of {job.total} items had been judged)"

        task = asyncio.create_task(run(), name=f"binex-calibration-{job.id}")
        self._tasks[job.id] = task
        task.add_done_callback(lambda _: self._forget(job.id))
        return job

    def _forget(self, job_id: str) -> None:
        self._tasks.pop(job_id, None)
        self._stops.pop(job_id, None)
        finished = [j.id for j in self._jobs.values() if not j.active]
        for old in finished[:-KEEP_FINISHED]:
            del self._jobs[old]

    def stop(self, job: CalibrationJob) -> None:
        """Make no new judge calls; what is judged already is still stored."""
        if job.active:
            job.status = "stopping"
            self._stops[job.id].set()

    async def stop_all(self, timeout: float) -> None:
        """Stop every job and wait for the reports (server shutdown)."""
        tasks = set(self._tasks.values())
        for job in self._jobs.values():
            self.stop(job)
        if not tasks:
            return
        _, late = await asyncio.wait(tasks, timeout=timeout)
        for task in late:
            task.cancel()


calibration_jobs = CalibrationJobs()  # module-level singleton, like run_tasks
