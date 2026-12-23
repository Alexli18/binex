"""Comparing runs whose adapter repeats artifact ids (#233).

Some adapters name an artifact after its node, so two runs share ids and an id
alone does not say which output is meant. Real CLI, adapters, SQLite and files.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from binex.cli.adapter_registry import _default_handler
from binex.cli.main import cli
from binex.models.artifact import Artifact
from binex.models.task import TaskNode

CHAINS = """\
class Chain:
    def __init__(self, name):
        self.name = name

    def invoke(self, value):
        return f"all about {self.name}"

cats, dogs, reader = Chain("cats"), Chain("dogs"), Chain("nothing")
"""

FLOW = """\
name: flow
nodes:
  a: {{agent: "langchain://repeated_chains.{topic}", outputs: [out]}}
  b: {{agent: "langchain://repeated_chains.reader", outputs: [out], depends_on: [a]}}
"""

# "local://" names its artifact after the node too, and works in `eval run`
EVAL_FLOW = """\
name: flow
nodes:
  topic: {agent: "human://input", outputs: [out]}
  a: {agent: "local://echo", outputs: [out], depends_on: [topic]}
  wait: {agent: "local://echo", outputs: [out], depends_on: [a]}
"""

SUITE = """\
name: topics
workflow: eval.yaml
cases:
  - {id: cats, inputs: {topic: cats}, asserts: [{type: contains, node: a, value: cats}]}
  - {id: dogs, inputs: {topic: dogs}, asserts: [{type: contains, node: a, value: dogs}]}
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "repeated_chains.py").write_text(CHAINS)
    # The adapter only checks that this package is there; it never imports it
    (tmp_path / "langchain_core.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "repeated_chains", raising=False)
    for topic in ("cats", "dogs"):
        (tmp_path / f"{topic}.yaml").write_text(FLOW.format(topic=topic))
    return tmp_path


def _binex(*args: str) -> dict[str, Any]:
    result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    payload: dict[str, Any] = json.loads(result.stdout)
    return payload


def _run(project: Path, topic: str) -> str:
    run_id: str = _binex("run", str(project / f"{topic}.yaml"))["run_id"]
    return run_id


def _outputs_of_a(run_a: str, run_b: str) -> tuple[bool, str, str]:
    step = next(s for s in _binex("diff", run_a, run_b)["steps"] if s["task_id"] == "a")
    return step["artifacts_changed"], step["content_a"], step["content_b"]


def test_diff_reads_each_side_from_its_own_run(project: Path) -> None:
    cats, dogs = _run(project, "cats"), _run(project, "dogs")
    assert _outputs_of_a(cats, dogs) == (True, "all about cats", "all about dogs")
    assert _outputs_of_a(dogs, cats) == (True, "all about dogs", "all about cats")


def test_diff_of_replays_finds_the_reused_outputs(project: Path) -> None:
    replays = []
    for topic in ("cats", "dogs"):
        run_id = _run(project, topic)
        for _ in range(2):
            run_id = _binex(
                "replay", run_id, "--from", "b", "--workflow", str(project / f"{topic}.yaml"),
            )["run_id"]
        replays.append(run_id)
    assert _outputs_of_a(*replays) == (True, "all about cats", "all about dogs")


def test_bisect_finds_the_node_that_changed(project: Path) -> None:
    report = _binex("bisect", _run(project, "cats"), _run(project, "dogs"), "--threshold", "1.0")
    nodes = {n["node_id"]: n["status"] for n in report["node_map"]}
    assert nodes == {"a": "content_diff", "b": "match"}


def test_parallel_eval_cases_check_their_own_output(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    both_cases = asyncio.Barrier(2)

    async def handler(task: TaskNode, inputs: list[Artifact]) -> list[Artifact]:
        # Both outputs of "a" are stored before the asserts read one of them
        if task.node_id == "wait":
            async with asyncio.timeout(10):
                await both_cases.wait()
        return await _default_handler(task, inputs)

    monkeypatch.setattr("binex.cli.adapter_registry._default_handler", handler)
    (project / "eval.yaml").write_text(EVAL_FLOW)
    (project / "suite.yaml").write_text(SUITE)

    result = _binex("eval", "run", str(project / "suite.yaml"), "--parallel", "2")

    assert [c["error"] for c in result["cases"]] == [None, None]
    checks = {c["case_id"]: [r["status"] for r in c["assert_results"]] for c in result["cases"]}
    assert checks == {"cats": ["passed"], "dogs": ["passed"]}
