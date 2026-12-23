"""Inputs of a node that runs after reused ones (#227).

A reused node's artifacts stay with the run that produced them, so a replay of a
replay has to find them there. Real CLI / HTTP app, engine, SQLite and artifact
files; only the LLM call is a stub that records the prompts it gets.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from binex.adapters.local import LocalPythonAdapter
from binex.cli.main import cli
from binex.models.artifact import Artifact, Lineage
from binex.models.workflow import WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.runtime.replay import ReplayEngine
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.memory import InMemoryExecutionStore
from binex.ui.run_tasks import run_tasks
from binex.ui.server import create_app

FLOW = """\
name: flow
nodes:
  first: {agent: "llm://stub/first", system_prompt: go, outputs: [out]}
  second: {agent: "llm://stub/second", system_prompt: go, outputs: [out], depends_on: [first]}
"""


class StubLLM:
    def __init__(self) -> None:
        self.prompts: dict[str, list[str]] = defaultdict(list)
        self.failing: set[str] = set()

    async def __call__(self, *, model: str, messages: list[dict[str, Any]], **_: Any) -> Any:
        node = model.split("/")[-1]
        self.prompts[node].append(str(messages))
        if node in self.failing:
            raise ValueError("model refused")
        message = SimpleNamespace(content=f"output of {node}", tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=None, model=model,
        )


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> StubLLM:
    stub = StubLLM()
    monkeypatch.setattr("litellm.acompletion", stub)
    return stub


@pytest.fixture
def flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    path = tmp_path / "flow.yaml"
    path.write_text(FLOW)
    return path


def _binex(*args: str) -> dict[str, Any]:
    result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return json.loads(result.stdout)


def _replay(run_id: str, flow: Path) -> dict[str, Any]:
    return _binex("replay", run_id, "--from", "second", "--workflow", str(flow))


def _all_got_the_input(llm: StubLLM, times: int) -> bool:
    return ["output of first" in p for p in llm.prompts["second"]] == [True] * times


def _runs(flow: Path) -> list[tuple[str]]:
    with sqlite3.connect(flow.parent / "store" / "binex.db") as con:
        return con.execute("SELECT run_id FROM runs").fetchall()


def test_replay_of_a_replay_gets_the_inputs(llm: StubLLM, flow: Path) -> None:
    run_id = _binex("run", str(flow))["run_id"]
    for _ in range(3):
        run_id = _replay(run_id, flow)["run_id"]
    assert len(llm.prompts["first"]) == 1  # reused each time
    assert _all_got_the_input(llm, 4), llm.prompts["second"]


def test_resume_of_a_resumed_run_gets_the_inputs(llm: StubLLM, flow: Path) -> None:
    llm.failing = {"second"}
    run_id = _binex("run", str(flow))["run_id"]
    run_id = _binex("resume", run_id)["run_id"]
    llm.failing = set()
    assert _binex("resume", run_id)["status"] == "completed"
    assert len(llm.prompts["first"]) == 1
    assert _all_got_the_input(llm, 3), llm.prompts["second"]


def test_replay_of_a_run_that_used_the_cache_gets_the_inputs(llm: StubLLM, flow: Path) -> None:
    _binex("run", str(flow), "--cache")
    cached = _binex("run", str(flow), "--cache")
    assert len(llm.prompts["second"]) == 1
    _replay(cached["run_id"], flow)
    assert len(llm.prompts["first"]) == 1
    assert _all_got_the_input(llm, 2), llm.prompts["second"]


@pytest.mark.parametrize("command", ["replay", "resume"])
def test_a_deleted_artifact_refuses_before_a_run_is_created(
    llm: StubLLM, flow: Path, command: str,
) -> None:
    llm.failing = {"second"}
    run_id = _binex("run", str(flow))["run_id"]
    shutil.rmtree(flow.parent / "store" / "artifacts" / run_id)
    options = ["--from", "second", "--workflow", str(flow)] if command == "replay" else []

    result = CliRunner().invoke(cli, [command, run_id, *options])

    assert result.exit_code == 1, result.output
    assert "'first'" in result.output and "no longer stored" in result.output
    assert _runs(flow) == [(run_id,)]
    assert len(llm.prompts["second"]) == 1


async def test_replay_of_a_replay_over_http(llm: StubLLM, flow: Path) -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        async def finished(path: str, body: dict[str, Any]) -> str:
            resp = await client.post(path, json=body)
            assert resp.status_code == 201, resp.text
            run_id: str = resp.json()["run_id"]
            async with asyncio.timeout(10):
                while run_tasks.owns(run_id):
                    await asyncio.sleep(0.01)
            return run_id

        def replay(run_id: str) -> dict[str, Any]:
            return {"run_id": run_id, "from_step": "second", "workflow_path": str(flow)}

        original = await finished("/runs", {"workflow_path": str(flow)})
        first = await finished("/runs/replay", replay(original))
        second = await finished("/runs/replay", replay(first))
        assert _all_got_the_input(llm, 3), llm.prompts["second"]

        shutil.rmtree(flow.parent / "store" / "artifacts" / original)
        refused = await client.post("/runs/replay", json=replay(second))
        assert refused.status_code == 422
        assert "no longer stored" in refused.json()["error"]
        assert len(_runs(flow)) == 3


async def test_an_id_used_by_several_runs_is_taken_from_the_right_one(tmp_path: Path) -> None:
    """Framework and CAO adapters name an artifact after its node, not uniquely."""
    seen: list[Any] = []

    def adapter(topic: str, node: str) -> LocalPythonAdapter:
        async def handle(task: Any, inputs: list[Artifact]) -> list[Artifact]:
            if node == "b":
                seen.append([a.content for a in inputs])
            return [Artifact(
                id=f"{node}_output", run_id=task.run_id, type="text", content=topic,
                lineage=Lineage(produced_by=node),
            )]
        return LocalPythonAdapter(handler=handle)

    spec = WorkflowSpec.model_validate({"name": "x", "nodes": {
        "a": {"agent": "local://a", "outputs": ["o"]},
        "b": {"agent": "local://b", "outputs": ["o"], "depends_on": ["a"]},
    }})
    runs = InMemoryExecutionStore()

    def register(engine: Any, topic: str) -> Any:
        for node in ("a", "b"):
            engine.dispatcher.register_adapter(f"local://{node}", adapter(topic, node))
        return engine

    latest: dict[str, str] = {}
    for topic in ("cats", "dogs"):
        files = FilesystemArtifactStore(str(tmp_path))
        engine = register(Orchestrator(artifact_store=files, execution_store=runs), topic)
        latest[topic] = (await engine.run_workflow(spec)).run_id
    seen.clear()
    for _ in range(2):
        for topic, run_id in latest.items():
            # A new store, as in a new process: its index is empty
            files = FilesystemArtifactStore(str(tmp_path))
            replay = register(ReplayEngine(runs, files), topic)
            latest[topic] = (await replay.replay(run_id, spec, from_step="b")).run_id
    assert seen == [["cats"], ["dogs"], ["cats"], ["dogs"]]
