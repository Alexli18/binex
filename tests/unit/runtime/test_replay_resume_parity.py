"""Replay and resume must honour the same node semantics as a normal run.

They used to drive nodes through their own batch loop and node executor,
which dropped foreach expansion, output_schema/repair/fallbacks config and
`when` conditions.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.runtime.dispatcher import Dispatcher
from binex.runtime.orchestrator import Orchestrator
from binex.runtime.replay import ReplayEngine
from binex.runtime.resume import ResumeEngine
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.workflow_spec.loader import load_workflow


def _art(task, content, type_="result"):
    return Artifact(
        id=f"art_{task.node_id}_{task.run_id}", run_id=task.run_id, type=type_,
        content=content, lineage=Lineage(produced_by=task.node_id),
    )


def _register(dispatcher: Dispatcher, handlers: dict) -> None:
    for agent, fn in handlers.items():
        dispatcher.register_adapter(agent, LocalPythonAdapter(handler=fn))


async def _parent_run(tmp_path: Path, wf: dict, handlers: dict):
    path = tmp_path / "wf.yaml"
    path.write_text(yaml.safe_dump(wf))
    es, ats = InMemoryExecutionStore(), InMemoryArtifactStore()
    orch = Orchestrator(artifact_store=ats, execution_store=es, interactive=False)
    _register(orch.dispatcher, handlers)
    summary = await orch.run_workflow(load_workflow(str(path)))
    return es, ats, summary, path


@pytest.mark.asyncio
async def test_resume_expands_foreach_like_a_normal_run(tmp_path):
    broken = {"on": True}

    async def mapper(task, inputs):
        return [_art(task, [{"id": "a"}, {"id": "b"}], "items")]

    async def worker(task, inputs):
        if broken["on"]:
            raise RuntimeError("worker down")
        return [_art(task, {"done": inputs[0].content if inputs else None})]

    handlers = {"local://map": mapper, "local://work": worker}
    wf = {"name": "fe", "nodes": {
        "map": {"agent": "local://map", "outputs": ["items"]},
        "work": {"agent": "local://work", "outputs": ["out"], "foreach": "map",
                 "on_item_failure": "fail_fast"},
    }}
    es, ats, parent, _ = await _parent_run(tmp_path, wf, handlers)
    assert parent.status == "failed"

    broken["on"] = False
    dispatcher = Dispatcher()
    _register(dispatcher, handlers)
    result = await ResumeEngine(es, ats, dispatcher=dispatcher).resume(parent.run_id)

    assert result.summary.status == "completed"
    arts = await ats.list_by_run(result.summary.run_id)
    agg = [a for a in arts if a.lineage.produced_by == "work::aggregate"]
    assert agg and agg[0].content["succeeded"] == 2


@pytest.mark.asyncio
async def test_replay_enforces_output_schema(tmp_path):
    good = {"on": True}

    async def seed(task, inputs):
        return [_art(task, "seed")]

    async def answer(task, inputs):
        return [_art(task, json.dumps({"answer": 1}) if good["on"] else "not json")]

    handlers = {"local://seed": seed, "local://answer": answer}
    wf = {"name": "schema", "nodes": {
        "a": {"agent": "local://seed", "outputs": ["result"]},
        "b": {"agent": "local://answer", "outputs": ["result"], "depends_on": ["a"],
              "output_schema": {"type": "object", "required": ["answer"]}},
    }}
    es, ats, parent, path = await _parent_run(tmp_path, wf, handlers)
    assert parent.status == "completed"

    good["on"] = False
    dispatcher = Dispatcher()
    _register(dispatcher, handlers)
    replayed = await ReplayEngine(es, ats, dispatcher=dispatcher).replay(
        parent.run_id, load_workflow(str(path)), from_step="b",
    )
    assert replayed.status == "failed", "invalid output must fail the schema gate"


@pytest.mark.asyncio
async def test_replay_honours_when_conditions(tmp_path):
    calls: list[str] = []

    async def gate(task, inputs):
        return [_art(task, "stop")]

    async def guarded(task, inputs):
        calls.append(task.run_id)
        return [_art(task, "ran")]

    handlers = {"local://gate": gate, "local://guarded": guarded}
    wf = {"name": "when", "nodes": {
        "a": {"agent": "local://gate", "outputs": ["result"]},
        "b": {"agent": "local://guarded", "outputs": ["result"], "depends_on": ["a"],
              "when": "${a.result} == go"},
    }}
    es, ats, parent, path = await _parent_run(tmp_path, wf, handlers)
    assert calls == []  # skipped in the original run

    dispatcher = Dispatcher()
    _register(dispatcher, handlers)
    replayed = await ReplayEngine(es, ats, dispatcher=dispatcher).replay(
        parent.run_id, load_workflow(str(path)), from_step="a",
    )
    assert calls == [], "replay ran a node whose `when` condition is false"
    assert replayed.status == "completed"


@pytest.mark.asyncio
async def test_replay_below_foreach_receives_the_aggregate(tmp_path):
    seen: list = []

    async def mapper(task, inputs):
        return [_art(task, [{"id": "a"}, {"id": "b"}, {"id": "c"}], "items")]

    async def worker(task, inputs):
        return [_art(task, {"done": True})]

    async def sink(task, inputs):
        seen.append([a.content for a in inputs])
        return [_art(task, "ok")]

    handlers = {"local://map": mapper, "local://work": worker, "local://sink": sink}
    wf = {"name": "fe-sink", "nodes": {
        "map": {"agent": "local://map", "outputs": ["items"]},
        "work": {"agent": "local://work", "outputs": ["out"], "foreach": "map"},
        "sink": {"agent": "local://sink", "outputs": ["result"], "depends_on": ["work"]},
    }}
    es, ats, parent, path = await _parent_run(tmp_path, wf, handlers)
    assert parent.status == "completed"
    seen.clear()

    dispatcher = Dispatcher()
    _register(dispatcher, handlers)
    replayed = await ReplayEngine(es, ats, dispatcher=dispatcher).replay(
        parent.run_id, load_workflow(str(path)), from_step="sink",
    )
    assert replayed.status == "completed"
    assert len(seen) == 1
    aggregate = seen[0][0]
    assert aggregate["total"] == 3 and aggregate["succeeded"] == 3
