"""Every round of a loop keeps its output (#235).

Framework adapters name an artifact after its node, so the second round of a
node used to overwrite the first. Real CLI, adapter, SQLite and files.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from binex.adapters.local import LocalPythonAdapter
from binex.cli import get_stores
from binex.cli.main import cli
from binex.models.artifact import Artifact, Lineage
from binex.models.task import TaskNode
from binex.models.workflow import WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.memory import InMemoryExecutionStore
from binex.stores.run_artifacts import RunArtifacts

CHAINS = """\
class Draft:
    n = 0

    def invoke(self, value):
        Draft.n += 1
        return f"draft {Draft.n}"

class Review:
    verdicts = ["rejected", "rejected", "approved"]

    def invoke(self, value):
        return Review.verdicts.pop(0)

draft, review = Draft(), Review()
"""

FLOW = """\
name: flow
nodes:
  draft: {agent: "langchain://round_chains.draft", outputs: [out]}
  review:
    agent: "langchain://round_chains.review"
    outputs: [out]
    depends_on: [draft]
    back_edge: {target: draft, when: "${review.out} == rejected", max_iterations: 5}
"""


@pytest.fixture
def flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "round_chains.py").write_text(CHAINS)
    # The adapter only checks that this package is there; it never imports it
    (tmp_path / "langchain_core.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "round_chains", raising=False)
    path = tmp_path / "flow.yaml"
    path.write_text(FLOW)
    return str(path)


def _cli(*args: str) -> dict[str, Any]:
    result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def _outputs(run_id: str, node: str) -> list[Artifact]:
    """The output of every execution of *node*, as its record names it."""
    async def read() -> list[Artifact]:
        exec_store, art_store = get_stores()
        try:
            found = RunArtifacts(exec_store, art_store)
            return [
                artifact
                for record in await exec_store.list_records(run_id) if record.task_id == node
                for artifact in await found.outputs(record)
            ]
        finally:
            await exec_store.close()

    return asyncio.run(read())


def test_every_round_keeps_its_output(flow: str) -> None:
    run_id = _cli("run", flow)["run_id"]

    drafts, reviews = _outputs(run_id, "draft"), _outputs(run_id, "review")
    assert [(a.id, a.content) for a in drafts] == [
        ("draft_output", "draft 1"), ("draft_output-r2", "draft 2"),
        ("draft_output-r3", "draft 3"),
    ]
    assert [a.content for a in reviews] == ["rejected", "rejected", "approved"]
    # Each review names the draft it read
    assert [a.lineage.derived_from for a in reviews] == [[a.id] for a in drafts]

    shown = _cli("artifacts", "show", "draft_output-r2", "--run", run_id)
    assert shown["content"] == "draft 2"


def test_round_after_a_reused_output(flow: str) -> None:
    """A replay takes the last draft over; a rejected one is written again."""
    first = _cli("run", flow)["run_id"]
    sys.modules["round_chains"].Review.verdicts[:] = ["rejected", "approved"]  # type: ignore[attr-defined]

    second = _cli("replay", first, "--from", "review", "--workflow", flow)["run_id"]

    drafts = _outputs(second, "draft")
    assert [a.content for a in drafts] == ["draft 3", "draft 4"]
    assert len({a.id for a in drafts}) == 2


def test_round_after_a_cache_hit(tmp_path: Path) -> None:
    """A cached first draft and the new second one get the same id from the adapter."""
    verdicts = ["approved", "rejected", "approved"]
    drafts_made: list[str] = []

    async def handler(task: TaskNode, _inputs: list[Artifact]) -> list[Artifact]:
        if task.node_id == "draft":
            drafts_made.append(f"draft {len(drafts_made) + 1}")
            kind, content = "text", drafts_made[-1]
        else:
            kind, content = "feedback", verdicts.pop(0)
        return [Artifact(
            id=f"{task.node_id}_output", run_id=task.run_id, type=kind, content=content,
            lineage=Lineage(produced_by=task.node_id),
        )]

    async def run() -> list[tuple[str, str]]:
        exec_store = InMemoryExecutionStore()
        art_store = FilesystemArtifactStore(str(tmp_path / "artifacts"))
        for review_prompt in ("be kind", "be strict"):
            orchestrator = Orchestrator(
                artifact_store=art_store, execution_store=exec_store,
                interactive=False, cache=True,
            )
            orchestrator.dispatcher.register_adapter(
                "local://writer", LocalPythonAdapter(handler=handler),
            )
            summary = await orchestrator.run_workflow(WorkflowSpec.model_validate({
                "name": "flow",
                "nodes": {
                    "draft": {"agent": "local://writer", "outputs": ["out"]},
                    "review": {
                        "agent": "local://writer", "outputs": ["out"],
                        "depends_on": ["draft"], "system_prompt": review_prompt,
                        "back_edge": {
                            "target": "draft", "when": "${review.out} == rejected",
                            "max_iterations": 5,
                        },
                    },
                },
            }))
        found = RunArtifacts(exec_store, art_store)
        return [
            (artifact.id, artifact.content)
            for record in await exec_store.list_records(summary.run_id)
            if record.task_id == "draft"
            for artifact in await found.outputs(record)
        ]

    assert asyncio.run(run()) == [
        ("draft_output", "draft 1"), ("draft_output-r2", "draft 2"),
    ]
    assert len(drafts_made) == 2  # the first draft of the second run was cached
