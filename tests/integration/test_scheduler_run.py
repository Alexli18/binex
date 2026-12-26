"""The scheduler runs real workflows and stops when asked (#254)."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from binex.cli import get_stores
from binex.scheduler import engine as engine_module
from binex.scheduler.engine import SchedulerEngine, scan_directory
from binex.scheduler.state import load_state

WORKFLOW = """
name: {name}
schedule: "{schedule}"
nodes:
  a:
    agent: "local://echo"
    outputs: [out]
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    return tmp_path


def _engine(project: Path) -> SchedulerEngine:
    state_path = project / ".binex" / "scheduler.json"
    return SchedulerEngine(
        workflows=scan_directory(project), state=load_state(state_path),
        state_path=state_path, scan_dir=project,
    )


async def _until(condition, seconds: float = 20) -> None:
    for _ in range(int(seconds * 20)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("nothing happened in time")


async def test_due_workflows_run_and_are_in_the_store(project: Path) -> None:
    # Two files may share a name, and a name need not be fit for a directory
    for file in ("one.yaml", "two.yaml"):
        (project / file).write_text(WORKFLOW.format(name="daily/report", schedule="0 9 * * *"))
    engine = _engine(project)
    for wf in engine.workflows:
        wf.next_run = datetime.now(UTC) - timedelta(minutes=1)
    loop = asyncio.create_task(engine.run_loop())

    await _until(lambda: len(engine.state.history) == 2)
    # Readable while the scheduler still runs: the web page shows it
    stored = load_state(project / ".binex" / "scheduler.json").history
    engine._request_shutdown()
    await asyncio.wait_for(loop, timeout=5)

    assert [h.status for h in stored] == ["completed", "completed"]
    store, _ = get_stores()
    try:
        runs = [await store.get_run(h.run_id) for h in stored]
    finally:
        await store.close()
    assert [r.status for r in runs if r] == ["completed", "completed"]
    assert len({h.run_id for h in stored}) == 2


async def test_rescan_follows_changed_and_deleted_files(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_module, "_RESCAN_INTERVAL", 0)
    for name in ("same", "changed", "deleted"):
        (project / f"{name}.yaml").write_text(WORKFLOW.format(name=name, schedule="0 9 * * *"))
    engine = _engine(project)
    due = datetime.now(UTC) - timedelta(seconds=5)
    for wf in engine.workflows:
        wf.next_run = due

    (project / "changed.yaml").write_text(WORKFLOW.format(name="changed", schedule="0 10 * * *"))
    (project / "deleted.yaml").unlink()
    (project / "new.yaml").write_text(WORKFLOW.format(name="new", schedule="0 11 * * *"))
    await engine._maybe_rescan()

    found = {wf.name: wf for wf in engine.workflows}
    assert {n: wf.schedule for n, wf in found.items()} == {
        "same": "0 9 * * *", "changed": "0 10 * * *", "new": "0 11 * * *",
    }
    assert found["same"].next_run == due  # a run that is due is not lost
    assert found["changed"].next_run > datetime.now(UTC)


async def test_a_file_registered_meanwhile_stays_registered(project: Path) -> None:
    (project / "a.yaml").write_text(WORKFLOW.format(name="a", schedule="0 9 * * *"))
    engine = _engine(project)
    (project / ".binex").mkdir()
    (project / ".binex" / "scheduler.json").write_text('{"registered": ["/elsewhere/b.yaml"]}')

    engine._save_state()

    assert load_state(project / ".binex" / "scheduler.json").registered == ["/elsewhere/b.yaml"]


def test_ctrl_c_ends_the_process_at_once(project: Path) -> None:
    (project / "a.yaml").write_text(WORKFLOW.format(name="a", schedule="0 0 1 1 *"))
    process = subprocess.Popen(
        [sys.executable, "-u", "-c",
         "import logging; logging.basicConfig(level='INFO');"
         "from binex.cli.main import main; main()", "scheduler", "start", "."],
        cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={**os.environ},
    )
    try:
        assert process.stdout is not None
        for line in process.stdout:
            if "Scheduler started" in line:  # the signal handlers are in place
                break
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=10) == 0
    finally:
        process.kill()
        process.wait()
