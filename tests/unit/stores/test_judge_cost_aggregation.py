"""#147: judge spend is part of the run total but not of any node's cost."""

from __future__ import annotations

import pytest

from binex.models.cost import CostRecord
from binex.models.execution import RunSummary
from binex.stores.backends.memory import InMemoryExecutionStore
from binex.stores.backends.sqlite import SqliteExecutionStore


def _rec(i: int, task: str, cost: float, source: str) -> CostRecord:
    return CostRecord(id=f"c{i}", run_id="r", task_id=task, cost=cost, source=source)


async def _fill(store) -> None:
    await store.create_run(RunSummary(run_id="r", workflow_name="wf", status="running",
                                      total_nodes=2))
    for rec in [
        _rec(1, "writer", 0.0340, "llm_tokens"),
        _rec(2, "researcher", 0.0120, "llm_tokens"),
        _rec(3, "writer::judge", 0.0005, "judge"),
        _rec(4, "writer::judge", 0.0003, "judge"),
        _rec(5, "call_x::replay", 0.5, "replay"),  # still excluded entirely
    ]:
        await store.record_cost(rec)


def _check(summary) -> None:
    assert summary.node_costs == pytest.approx({"writer": 0.0340, "researcher": 0.0120})
    assert summary.judge_cost == pytest.approx(0.0008)
    assert summary.total_cost == pytest.approx(0.0468)


@pytest.mark.asyncio
async def test_memory_store() -> None:
    store = InMemoryExecutionStore()
    await _fill(store)
    _check(await store.get_run_cost_summary("r"))
    assert await store.get_node_cost("r", "writer") == pytest.approx(0.0340)


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh_instance", [False, True], ids=["in-memory-totals", "sql"])
async def test_sqlite_store(tmp_path, fresh_instance: bool) -> None:
    db = str(tmp_path / "binex.db")
    store = SqliteExecutionStore(db)
    try:
        await _fill(store)
        if fresh_instance:  # another process: totals come from SQL, not memory
            await store.close()
            store = SqliteExecutionStore(db)
        _check(await store.get_run_cost_summary("r"))
        assert await store.get_node_cost("r", "writer") == pytest.approx(0.0340)
    finally:
        await store.close()
