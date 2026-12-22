"""Cancelling the task that awaits Orchestrator.run_workflow (#182)."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, ExecutionResult
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


class Adapter:
    """`paid` returns at once with a cost; any other node blocks."""

    def __init__(self) -> None:
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.interrupted: list[str] = []
        self.closed = 0

    async def execute(self, task: Any, inputs: Any, trace_id: str) -> ExecutionResult:
        if task.node_id != "paid":
            self.blocked.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.interrupted.append(task.node_id)
                raise
        return ExecutionResult(
            artifacts=[Artifact(
                id=f"art_{task.node_id}", run_id=task.run_id, type="text", content="x",
                lineage=Lineage(produced_by=task.node_id),
            )],
            cost=CostRecord(
                id=f"c_{task.node_id}", run_id=task.run_id, task_id=task.node_id,
                cost=0.25, source="llm_tokens",
            ),
        )

    async def close(self) -> None:
        self.closed += 1


def _workflow(**slow: Any) -> dict[str, Any]:
    return {"name": "w", "nodes": {
        "paid": {"agent": "x://a", "outputs": ["o"]},
        "slow": {"agent": "x://a", "outputs": ["o"], "depends_on": ["paid"], **slow},
        "later": {"agent": "x://a", "outputs": ["o"], "depends_on": ["slow"]},
    }}


def _orchestrator() -> tuple[Orchestrator, InMemoryExecutionStore, Adapter]:
    store, adapter = InMemoryExecutionStore(), Adapter()
    orch = Orchestrator(InMemoryArtifactStore(), store, interactive=False)
    orch.dispatcher.register_adapter("x://a", adapter)  # type: ignore[arg-type]
    orch.dispatcher._mcp_manager = AsyncMock()  # type: ignore[attr-defined]
    return orch, store, adapter


@pytest.mark.parametrize("slow", [{}, {"heartbeat_timeout_ms": 60000}, {"deadline_ms": 60000}])
async def test_cancel_stops_nodes_keeps_cost_and_releases_connections(slow) -> None:
    orch, store, adapter = _orchestrator()
    run = asyncio.create_task(orch.run_workflow(_workflow(**slow), run_id="r"))
    async with asyncio.timeout(5):
        await adapter.blocked.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await asyncio.sleep(0)

    assert adapter.interrupted == ["slow"]
    stored = await store.get_run("r")
    assert stored is not None
    assert (stored.status, stored.completed_nodes) == ("cancelled", 1)
    assert stored.total_cost == 0.25
    assert stored.completed_at is not None
    assert [r.task_id for r in await store.list_records("r")] == ["paid"]
    assert adapter.closed == 1
    orch.dispatcher._mcp_manager.close_all.assert_awaited_once()  # type: ignore[attr-defined]


async def test_connections_are_released_when_the_engine_crashes() -> None:
    orch, store, adapter = _orchestrator()
    store.get_run_cost_summary = AsyncMock(side_effect=RuntimeError("disk"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="disk"):
        await orch.run_workflow(_workflow(), run_id="r")
    assert adapter.closed == 1
    orch.dispatcher._mcp_manager.close_all.assert_awaited_once()  # type: ignore[attr-defined]


async def test_finishing_does_not_overwrite_a_cancelled_status() -> None:
    """`binex cancel` marks the run from another process and cannot stop it."""
    orch, store, adapter = _orchestrator()
    run = asyncio.create_task(orch.run_workflow(_workflow(), run_id="r"))
    async with asyncio.timeout(5):
        await adapter.blocked.wait()
    marked = await store.get_run("r")
    assert marked is not None
    await store.update_run(marked.model_copy(update={"status": "cancelled"}))
    adapter.release.set()

    summary = await run
    stored = await store.get_run("r")
    assert summary.status == "cancelled"
    assert stored is not None
    assert (stored.status, stored.completed_nodes, stored.total_cost) == ("cancelled", 3, 0.75)
