"""A loop makes progress with the node cache on (#247). Real orchestrator, cache and files.

The reviewer's verdict is plain text here, so the writer gets no feedback: its
second round has the same prompt and inputs as the first.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.models.execution import ExecutionRecord
from binex.models.task import TaskNode
from binex.models.workflow import WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.stores.run_artifacts import RunArtifacts


class Loop:
    """draft -> review -> draft ..., until the review approves. Runs share one cache."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.executed: list[str] = []
        self.verdicts: list[str] = []
        self.draft: dict[str, Any] = {}

    async def _handler(self, task: TaskNode, _inputs: list[Artifact]) -> list[Artifact]:
        self.executed.append(task.node_id)
        content = (
            f"draft {self.executed.count('draft')}" if task.node_id == "draft"
            else self.verdicts.pop(0)
        )
        return [Artifact(
            id=f"{task.node_id}_output", run_id=task.run_id, type="text", content=content,
            lineage=Lineage(produced_by=task.node_id),
        )]

    def run(self, **options: Any) -> tuple[str, list[str], list[ExecutionRecord]]:
        """Status, the outputs of draft and then of review, and the records."""
        return asyncio.run(self._run(options))

    async def _run(self, options: dict[str, Any]) -> tuple[str, list[str], list[ExecutionRecord]]:
        exec_store = SqliteExecutionStore(str(self.tmp_path / "binex.db"))
        art_store = FilesystemArtifactStore(str(self.tmp_path / "artifacts"))
        try:
            orchestrator = Orchestrator(
                artifact_store=art_store, execution_store=exec_store,
                interactive=False, **options,
            )
            orchestrator.dispatcher.register_adapter(
                "local://x", LocalPythonAdapter(handler=self._handler),
            )
            summary = await orchestrator.run_workflow(WorkflowSpec.model_validate({
                "name": "loop",
                "nodes": {
                    "draft": {"agent": "local://x", "outputs": ["o"], **self.draft},
                    "review": {
                        "agent": "local://x", "outputs": ["o"], "depends_on": ["draft"],
                        "back_edge": {
                            "target": "draft", "when": "${review.o} == rejected",
                            "max_iterations": 4,
                        },
                    },
                },
            }))
            records = sorted(
                await exec_store.list_records(summary.run_id), key=lambda r: r.task_id,
            )
            found = RunArtifacts(exec_store, art_store)
            contents = [str(a.content) for r in records for a in await found.outputs(r)]
            return summary.status, contents, records
        finally:
            await exec_store.close()


@pytest.fixture
def loop(tmp_path: Path) -> Loop:
    return Loop(tmp_path)


ROUNDS = ["draft 1", "draft 2", "rejected", "approved"]


def test_the_second_round_really_runs(loop: Loop) -> None:
    loop.verdicts = ["rejected", "approved"]

    status, contents, _ = loop.run(cache=True)

    assert loop.executed == ["draft", "review"] * 2
    assert (status, contents) == ("completed", ROUNDS)


@pytest.mark.parametrize("options", [{"cache": True}, {"cache": True, "offline": True}])
def test_the_next_run_repeats_every_round_from_the_cache(
    loop: Loop, options: dict[str, Any],
) -> None:
    loop.verdicts = ["rejected", "approved"]
    loop.run(cache=True)

    status, contents, _ = loop.run(**options)

    assert len(loop.executed) == 4  # nothing after the first run
    assert (status, contents) == ("completed", ROUNDS)


def test_a_cached_round_shows_its_own_judge_result(
    loop: Loop, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def judge(_assertion: Any, text: str) -> tuple[str, str]:
        return "passed", f"read {text}"

    monkeypatch.setattr("binex.eval.judge.make_judge", lambda **_: judge)
    loop.draft = {"assertions": [{"judge": "is it a draft?"}]}
    loop.verdicts = ["rejected", "approved"]
    loop.run(cache=True)

    _, _, records = loop.run(cache=True)

    shown = [r.assertions[0].detail for r in records if r.task_id == "draft" and r.assertions]
    assert shown == ["read draft 1", "read draft 2"]
