"""GET /runs/{id}/debug returns the tool calls stored on a node's record (#179)."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus
from binex.stores.backends.memory import InMemoryArtifactStore

OK_CALL = {
    "round": 1, "name": "calculator", "arguments": {"expression": "2+3"}, "result": "5",
}
CUT_CALL = {**OK_CALL, "round": 2, "result": "x" * 2000, "result_truncated": True}
FAILED_CALL = {
    "round": 2, "name": "calculator", "arguments": None,
    "result": "Error: invalid JSON arguments", "error": "invalid JSON arguments: line 1",
}


async def _debug_node(client: Any, store: Any, calls: list[dict[str, Any]] | None) -> Any:
    """The node as the UI gets it, after the record went through SQLite."""
    await store.create_run(RunSummary(
        run_id="run-1", workflow_name="w", status="completed", total_nodes=1,
    ))
    await store.record(ExecutionRecord(
        id="rec-1", run_id="run-1", task_id="math", agent_id="llm://m",
        status=TaskStatus.COMPLETED, latency_ms=1, trace_id="t", tool_calls=calls,
    ))
    with patch(
        "binex.ui.api.debug._get_stores", return_value=(store, InMemoryArtifactStore()),
    ):
        response = await client.get("/api/v1/runs/run-1/debug")
    assert response.status_code == 200, response.text
    (node,) = response.json()["nodes"]
    return node


@pytest.mark.asyncio
async def test_calls_keep_their_order_result_and_error(client, sqlite_store) -> None:
    node = await _debug_node(client, sqlite_store, [OK_CALL, CUT_CALL, FAILED_CALL])
    assert node["tool_calls"] == [OK_CALL, CUT_CALL, FAILED_CALL]
    assert "error" not in node["tool_calls"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, []])
async def test_no_calls_is_null(client, sqlite_store, stored) -> None:
    """SQLite writes an empty list as NULL, so the API cannot tell the two apart."""
    node = await _debug_node(client, sqlite_store, stored)
    assert node["tool_calls"] is None
