"""Over the real MCP protocol: tool errors carry isError; successes don't."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from binex.mcp_server import server
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


@pytest.mark.asyncio
async def test_not_found_is_reported_as_a_protocol_error():
    stores = (InMemoryExecutionStore(), InMemoryArtifactStore())
    with patch.object(server, "_get_stores", return_value=stores):
        async with create_connected_server_and_client_session(server.mcp) as client:
            result = await client.call_tool("get_run_status", {"run_id": "ghost"})
    assert result.isError is True
    body = json.loads(result.content[0].text)
    assert body["code"] == "not_found"


@pytest.mark.asyncio
async def test_success_is_not_flagged_as_error():
    stores = (InMemoryExecutionStore(), InMemoryArtifactStore())
    with patch.object(server, "_get_stores", return_value=stores):
        async with create_connected_server_and_client_session(server.mcp) as client:
            result = await client.call_tool("list_runs", {})
    assert result.isError is False
    assert "runs" in json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_replay_node_exposes_allow_drift_to_clients():
    from unittest.mock import AsyncMock

    stores = (InMemoryExecutionStore(), InMemoryArtifactStore())
    handler = AsyncMock(return_value={"new_run_id": "r2", "status": "completed"})
    with patch.object(server, "_get_stores", return_value=stores), \
         patch.object(server._t, "replay_node", handler):
        async with create_connected_server_and_client_session(server.mcp) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "allow_drift" in tools["replay_node"].inputSchema["properties"]
            await client.call_tool(
                "replay_node", {"run_id": "r1", "node_id": "n", "allow_drift": True},
            )
    assert handler.await_args.kwargs["allow_drift"] is True
