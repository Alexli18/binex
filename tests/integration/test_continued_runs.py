"""Runs that continue a killed or failed one (#256, #257, #258, #260).

A real `binex run` process is killed while the model answers, then `binex resume`
goes on. Only the model is replaced, by a local HTTP server.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.adapters.local import LocalPythonAdapter
from binex.cli.main import cli
from binex.models.artifact import Artifact, Lineage
from binex.models.task import TaskNode
from binex.models.workflow import WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.runtime.replay import ReplayEngine
from binex.runtime.resume import ResumeEngine, ResumeError
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from tests.integration.openai_server import OpenAIServer


class Project:
    """A workflow whose nodes say ``STEP=<node>`` and answer ``<node> v<n>``."""

    def __init__(self, server: OpenAIServer, folder: Path) -> None:
        self.server, self.file = server, folder / "flow.yaml"
        self.calls: Counter[str] = Counter()
        self.prompts: list[tuple[str, str]] = []  # (node, what it was given)
        self.replies: dict[str, Callable[[int], str]] = {}
        self.stop_at: tuple[str, int] | None = None
        self.failing: set[str] = set()
        self.reached = threading.Event()
        self.released = threading.Event()
        server.reply = self._reply

    def _reply(self, _: int, body: dict) -> int | tuple[str | None, str]:
        node = re.search(r"STEP=(\w+)", body["messages"][0]["content"])[1]  # type: ignore[index]
        self.calls[node] += 1
        self.prompts.append((node, body["messages"][-1]["content"]))
        if self.stop_at == (node, self.calls[node]):
            self.reached.set()
            self.released.wait(30)
        if node in self.failing:
            return 400
        number = self.calls[node]
        return self.replies.get(node, lambda n: f"{node} v{n}")(number), "stop"

    def write(self, text: str) -> None:
        self.file.write_text(re.sub(
            r"^  (\w+): \{", r'  \1: {agent: "llm://openai/gpt-4o-mini", '
            r'system_prompt: "STEP=\1", outputs: [out], ', text, flags=re.M,
        ))

    def run_and_kill(self, *command: str, at: tuple[str, int]) -> None:
        """Start the command and kill it while *at* (node, n-th call) is answered."""
        self.stop_at = at
        self.reached.clear()
        self.released.clear()
        process = subprocess.Popen(
            [sys.executable, "-m", "binex", *(command or ("run", str(self.file)))],
            env={**os.environ}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            assert self.reached.wait(60), f"never got to {at}"
        finally:
            process.kill()
            process.communicate()
            self.released.set()
            self.stop_at = None
        self.calls.clear()
        self.prompts.clear()

    def binex(self, *args: str, code: int = 0) -> str:
        result = CliRunner().invoke(cli, list(args), input="")
        assert result.exit_code == code, result.output
        return result.output


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Project]:
    server = OpenAIServer()
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_API_BASE", server.url)
    monkeypatch.setenv("BINEX_PRICING_OFFLINE", "1")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)
    try:
        yield Project(server, tmp_path)
    finally:
        server.close()


LOOP = """\
name: loop
nodes:
  draft: {}
  review: {depends_on: [draft], back_edge: {target: draft, max_iterations: 1,
           when: "${review.out} != OK"}}
  publish: {depends_on: [review, draft]}
"""


def test_review_runs_again_on_the_new_draft(project: Project) -> None:
    project.write(LOOP)
    project.replies["review"] = lambda n: "REJECTED"
    project.run_and_kill(at=("review", 2))
    project.replies["review"] = lambda n: "OK"

    project.binex("resume", "latest", "--force")

    assert [node for node, _ in project.prompts] == ["review", "publish"]
    assert "draft v2" in project.prompts[0][1]
    assert "draft v2" in project.prompts[1][1]


def test_a_rejected_draft_is_written_again(project: Project) -> None:
    project.write(LOOP)
    project.replies["review"] = lambda n: "REJECTED"
    project.run_and_kill(at=("draft", 2))
    project.replies["draft"] = lambda n: "second draft"

    project.binex("resume", "latest", "--force")

    # One repetition is allowed, and this is it: no third draft
    assert [node for node, _ in project.prompts] == ["draft", "review", "publish"]
    assert "second draft" in project.prompts[2][1]


def test_an_accepted_loop_stays_closed(project: Project) -> None:
    """Rejected, but the limit was reached: also the second resume keeps to that."""
    project.write(LOOP)
    project.replies["review"] = lambda n: "REJECTED"
    project.run_and_kill(at=("publish", 1))
    project.run_and_kill("resume", "latest", "--force", at=("publish", 1))

    project.binex("resume", "latest", "--force")

    assert [node for node, _ in project.prompts] == ["publish"]
    assert "draft v2" in project.prompts[0][1]


def test_rounds_of_a_pattern_are_continued(project: Project) -> None:
    prompts = ", ".join(f"{s}: {{prompt: 'STEP={s}'}}" for s in ("actor", "reflector"))
    project.file.write_text(
        "name: p\nnodes:\n  p:\n    agent: llm://openai/gpt-4o-mini\n    pattern: reflexion\n"
        f"    outputs: [result]\n    config: {{rounds: 3, steps: {{{prompts}}}}}\n"
    )
    project.binex("run", str(project.file))
    whole = [node for node, _ in project.prompts]
    assert whole.count("actor") == 3
    project.calls.clear()
    project.prompts.clear()

    project.run_and_kill(at=("reflector", 2))
    project.binex("resume", "latest", "--force")

    # Killed in the review of round 2: that review, then round 3
    assert [node for node, _ in project.prompts] == whole[-3:]


def test_a_failed_node_is_not_reused(project: Project) -> None:
    project.write("""\
name: side
nodes:
  a: {}
  b: {}
  report: {depends_on: [a, b]}
""")
    project.failing = {"b"}
    project.binex("run", str(project.file), code=1)
    project.failing = set()
    project.calls.clear()
    project.prompts.clear()

    output = project.binex(
        "replay", "latest", "--from", "report", "--workflow", str(project.file),
    )

    assert "Node 'b' did not complete" in output
    assert [node for node, _ in project.prompts] == ["b", "report"]
    assert "a v1" in project.prompts[1][1] and "b v1" in project.prompts[1][1]


def test_spend_of_a_killed_run_counts_toward_the_budget(project: Project) -> None:
    # A call costs $0.00000375: the budget is spent after two
    project.write("""\
name: money
budget: {max_cost: 0.000005, policy: stop}
nodes:
  a: {}
  b: {depends_on: [a]}
  c: {depends_on: [b]}
""")
    project.run_and_kill(at=("b", 1))

    project.binex("resume", "latest", "--force", code=1)

    assert [node for node, _ in project.prompts] == ["b"]


# -- files of the workspace --------------------------------------------------

FILES = {
    "name": "files", "workspace": {"source": "empty"},
    "nodes": {
        "write": {"agent": "local://write", "outputs": ["o"], "workspace": "write"},
        "more": {"agent": "local://more", "outputs": ["o"], "workspace": "write",
                 "depends_on": ["write"]},
        "read": {"agent": "local://read", "outputs": ["o"], "workspace": "read",
                 "depends_on": ["more"]},
    },
}


class FileNodes:
    def __init__(self, folder: Path) -> None:
        self.stores = InMemoryExecutionStore(), InMemoryArtifactStore()
        self.spec = WorkflowSpec(**FILES, source_path=str(folder / "flow.yaml"))
        self.failing: set[str] = set()
        self.seen: list[str] = []

    async def _node(self, task: TaskNode, inputs: list[Artifact]) -> list[Artifact]:
        root = Path(task.config["_workspace_root"])
        if task.node_id == "read":
            self.seen = sorted(p.name for p in root.iterdir() if p.name != ".git")
        else:
            (root / f"{task.node_id}.txt").write_text(task.run_id)
        if task.node_id in self.failing:
            raise ValueError("stopped")
        return [Artifact(id=f"art_{task.node_id}", run_id=task.run_id, type="o",
                         content="ok", lineage=Lineage(produced_by=task.node_id))]

    def ready(self, engine: Orchestrator | ReplayEngine):
        for node in self.spec.nodes.values():
            engine.dispatcher.register_adapter(node.agent, LocalPythonAdapter(self._node))
        return engine

    async def run(self) -> str:
        exec_store, art_store = self.stores
        orch = self.ready(Orchestrator(art_store, exec_store))
        return (await orch.run_workflow(self.spec)).run_id


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FileNodes:
    monkeypatch.chdir(tmp_path)
    return FileNodes(tmp_path)


async def test_resume_and_replay_have_the_files(files: FileNodes, tmp_path: Path) -> None:
    files.failing = {"read"}
    first = await files.run()
    files.failing = set()

    resumed = await files.ready(ResumeEngine(*files.stores)).resume(first, spec=files.spec)
    assert resumed.summary.status == "completed"
    assert files.seen == ["more.txt", "write.txt"]

    # The files are there as of the replayed step, also from a resumed run
    replayed = await files.ready(ReplayEngine(*files.stores)).prepare_replay(
        resumed.summary.run_id, files.spec, "more",
    )
    assert replayed.reused.workspace is not None
    await files.ready(ReplayEngine(*files.stores)).execute(replayed)
    root = tmp_path / ".binex" / "workspaces" / replayed.run_id
    assert (root / "write.txt").read_text() == first
    assert (root / "more.txt").read_text() == replayed.run_id


async def test_lost_files_are_an_error(files: FileNodes, tmp_path: Path) -> None:
    import shutil

    files.failing = {"read"}
    first = await files.run()
    shutil.rmtree(tmp_path / ".binex" / "workspaces" / first)

    with pytest.raises(ResumeError, match="does not exist any more"):
        await files.ready(ResumeEngine(*files.stores)).resume(first, spec=files.spec)
    with pytest.raises(ValueError, match="does not exist any more"):
        await files.ready(ReplayEngine(*files.stores)).replay(first, files.spec, "read")
    assert len(await files.stores[0].list_runs()) == 1
