"""Regression tests: a crashed node keeps its failure cause; prompts never
block the event loop; eval runs are non-interactive."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest

from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


def _two_node_workflow() -> WorkflowSpec:
    return WorkflowSpec(
        name="robustness",
        nodes={
            "A": NodeSpec(agent="local://echo", outputs=["result"]),
            "B": NodeSpec(agent="local://echo", outputs=["result"], depends_on=["A"]),
        },
    )


@pytest.mark.asyncio
async def test_crashed_node_is_marked_failed_with_cause_recorded():
    exec_store, art_store = InMemoryExecutionStore(), InMemoryArtifactStore()
    events: list[dict] = []

    async def on_event(evt):
        events.append(evt)

    orch = Orchestrator(
        artifact_store=art_store, execution_store=exec_store,
        event_callback=on_event, interactive=False,
    )
    from binex.cli.adapter_registry import register_workflow_adapters
    spec = _two_node_workflow()
    register_workflow_adapters(orch.dispatcher, spec)

    original = orch._execute_node

    async def crashing(spec, dag, scheduler, run_id, trace_id, node_id, *a, **kw):
        if node_id == "B":
            raise RuntimeError("store exploded")
        return await original(spec, dag, scheduler, run_id, trace_id, node_id, *a, **kw)

    orch._execute_node = crashing  # type: ignore[method-assign]
    summary = await orch.run_workflow(spec)

    assert summary.status == "failed"
    assert summary.failed_nodes == 1
    records = await exec_store.list_records(summary.run_id)
    b = [r for r in records if r.task_id == "B"]
    assert b, "crashed node must still get an execution record"
    assert "store exploded" in (b[0].error or "")
    assert any(e.get("type") == "node:failed" and e.get("node_id") == "B" for e in events)


@pytest.mark.asyncio
async def test_interactive_confirm_does_not_block_event_loop():
    orch = Orchestrator(
        artifact_store=InMemoryArtifactStore(),
        execution_store=InMemoryExecutionStore(),
        interactive=True,
    )

    def slow_confirm(*_a, **_kw):
        time.sleep(0.3)  # a human thinking — blocking by nature
        return False

    ticked: list[float] = []

    async def ticker():
        await asyncio.sleep(0.05)
        ticked.append(time.monotonic())

    with patch("binex.runtime.orchestrator.click.confirm", slow_confirm):
        start = time.monotonic()
        answer, _ = await asyncio.gather(orch._confirm("go?"), ticker())

    assert answer is False
    assert ticked and ticked[0] - start < 0.25, "event loop was blocked by the prompt"


@pytest.mark.asyncio
async def test_golden_eval_runs_non_interactive(tmp_path):
    wf = tmp_path / "wf.yaml"
    wf.write_text(
        "name: g\nnodes:\n  a:\n    agent: local://echo\n    outputs: [result]\n"
    )
    seen: dict = {}
    real_init = Orchestrator.__init__

    def spy_init(self, *a, **kw):
        seen.update(kw)
        real_init(self, *a, **kw)

    stores = (InMemoryExecutionStore(), InMemoryArtifactStore())
    with patch.object(Orchestrator, "__init__", spy_init), \
         patch("binex.cli.get_stores", return_value=stores):
        from binex.eval.golden import run_eval
        await run_eval(str(wf))

    assert seen.get("interactive") is False
