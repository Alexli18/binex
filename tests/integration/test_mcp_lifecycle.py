"""#186: MCP servers of a run are closed properly, however the run ends.

A real stdio server of the official SDK, started by the real client; only the
model is stubbed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import litellm
import pytest

from binex.models.workflow import McpServerConfig
from binex.tools.mcp_client import McpClientManager

SERVER = '''\
import asyncio, os, sys
from mcp.server.fastmcp import FastMCP

with open(sys.argv[1], "a") as f:
    f.write(f"{os.getpid()}\\n")
app = FastMCP("t")

@app.tool()
async def ping() -> str:
    return "pong"

@app.tool()
async def hang() -> str:
    await asyncio.sleep(60)
    return ""

@app.tool()
async def die() -> str:
    os._exit(1)

@app.tool()
async def bad() -> str:
    raise ValueError("no such city")

app.run()
'''

_real = litellm.acompletion


@pytest.fixture
def config(tmp_path: Path) -> McpServerConfig:
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    return McpServerConfig(command=sys.executable, args=[str(script), str(tmp_path / "pids")])


def _pids(tmp_path: Path) -> list[int]:
    path = tmp_path / "pids"
    return [int(p) for p in path.read_text().split()] if path.exists() else []


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _assert_clean(tmp_path: Path, caplog: pytest.LogCaptureFixture, servers: int = 1) -> None:
    pids = _pids(tmp_path)
    assert len(pids) == servers
    assert [p for p in pids if _alive(p)] == []
    noisy = [r.getMessage() for r in caplog.records
             if r.name in ("asyncio", "binex.tools.mcp_client") and r.levelno >= logging.WARNING]
    assert noisy == []


def _workflow(config: McpServerConfig, nodes: str) -> Any:
    from binex.workflow_spec.loader import load_workflow_from_string

    return load_workflow_from_string(
        f"name: m\nmcp_servers:\n  srv: {{command: '{config.command}', args: {config.args}}}\n"
        f"nodes:\n{nodes}"
    )


def _node(name: str, tool: str) -> str:
    return (f"  {name}: {{agent: 'llm://gpt-4o-mini', system_prompt: {tool}, outputs: [o], "
            "tools: ['mcp://srv']}\n")


async def _model(**kwargs: Any) -> Any:
    """Calls the tool named in the system prompt, then ends or fails."""
    tool = kwargs["messages"][0]["content"]
    if any(m["role"] == "tool" for m in kwargs["messages"]):
        return await _real(**kwargs, mock_response="done")
    return await _real(**kwargs, mock_response="", mock_tool_calls=[{
        "id": "1", "type": "function",
        "function": {"name": f"srv__{tool}", "arguments": "{}"},
    }])


async def _run(spec: Any, *, cancel_when: Path | None = None) -> Any:
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.runtime.orchestrator import Orchestrator
    from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore

    orch = Orchestrator(InMemoryArtifactStore(), InMemoryExecutionStore())
    register_workflow_adapters(orch.dispatcher, spec)
    task = asyncio.create_task(orch.run_workflow(spec))
    if cancel_when is not None:
        async with asyncio.timeout(20):
            while not cancel_when.exists():
                await asyncio.sleep(0.05)
        await asyncio.sleep(1)  # past the connection, inside the tool call
        task.cancel()
    return await task


async def test_completed_run_with_two_nodes_at_once(tmp_path, config, caplog) -> None:
    spec = _workflow(config, _node("a", "ping") + _node("b", "ping"))
    with patch("litellm.acompletion", _model):
        summary = await _run(spec)
    assert summary.status == "completed"
    _assert_clean(tmp_path, caplog)  # one server, although both nodes connected


async def test_failed_run(tmp_path, config, caplog) -> None:
    async def failing(**kwargs: Any) -> Any:
        if any(m["role"] == "tool" for m in kwargs["messages"]):
            raise litellm.BadRequestError("no", model="m", llm_provider="openai")
        return await _model(**kwargs)

    with patch("litellm.acompletion", failing):
        summary = await _run(_workflow(config, _node("a", "ping")))
    assert summary.status == "failed"
    _assert_clean(tmp_path, caplog)


async def test_cancelled_run(tmp_path, config, caplog) -> None:
    with patch("litellm.acompletion", _model), pytest.raises(asyncio.CancelledError):
        await _run(_workflow(config, _node("a", "hang")), cancel_when=tmp_path / "pids")
    _assert_clean(tmp_path, caplog)


async def test_server_that_dies_during_a_call_does_not_hang(tmp_path, config) -> None:
    mgr = McpClientManager({"srv": config})
    try:
        tools = {t.name: t for t in await mgr.get_tools("srv")}
        with pytest.raises(Exception, match="stopped during the request"):
            async with asyncio.timeout(15):
                await tools["srv__die"].callable()
    finally:
        await mgr.close_all()
    assert [p for p in _pids(tmp_path) if _alive(p)] == []


async def test_a_server_that_does_not_start_can_be_tried_again(tmp_path, config) -> None:
    servers = {"srv": McpServerConfig(command=str(tmp_path / "missing"), args=[])}
    mgr = McpClientManager(servers)
    with pytest.raises(FileNotFoundError):
        await mgr.connect("srv")
    mgr._configs["srv"] = config
    try:
        assert len(await mgr.get_tools("srv")) == 4
    finally:
        await mgr.close_all()


async def test_a_server_that_died_is_started_again(tmp_path, config, caplog) -> None:
    mgr = McpClientManager({"srv": config})
    try:
        tools = {t.name: t for t in await mgr.get_tools("srv")}
        os.kill(_pids(tmp_path)[0], signal.SIGKILL)
        while _alive(_pids(tmp_path)[0]):
            await asyncio.sleep(0.05)
        async with asyncio.timeout(15):  # both nodes notice at the same time
            answers = await asyncio.gather(*(tools["srv__ping"].callable() for _ in range(2)))
    finally:
        await mgr.close_all()
    assert answers == ["pong", "pong"]
    assert len(_pids(tmp_path)) == 2
    assert [p for p in _pids(tmp_path) if _alive(p)] == []


async def test_an_error_of_a_tool_is_an_error(tmp_path, config) -> None:
    from binex.tools import run_tool_call

    mgr = McpClientManager({"srv": config})
    try:
        tools = {t.name: t for t in await mgr.get_tools("srv")}
        outcome = await run_tool_call(tools["srv__bad"], {})
    finally:
        await mgr.close_all()
    assert outcome.error is not None
    assert "no such city" in outcome.error
    assert "no such city" in outcome.result  # the model is told as well


PAGED = """\
import asyncio
import mcp.types as t
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

app = Server("t")

@app.list_tools()
async def tools(request: t.ListToolsRequest) -> t.ListToolsResult:
    page = int(request.params.cursor) if request.params and request.params.cursor else 1
    return t.ListToolsResult(
        tools=[t.Tool(name=f"tool{page}", inputSchema={"type": "object"})],
        nextCursor=str(page + 1) if page < 3 else None,
    )

async def main():
    async with stdio_server() as (r, w):
        await app.run(r, w, app.create_initialization_options())

asyncio.run(main())
"""


async def test_every_page_of_tools_is_read(tmp_path) -> None:
    script = tmp_path / "paged.py"
    script.write_text(PAGED)
    mgr = McpClientManager({"srv": McpServerConfig(command=sys.executable, args=[str(script)])})
    try:
        async with asyncio.timeout(15):
            names = [t.name for t in await mgr.get_tools("srv")]
    finally:
        await mgr.close_all()
    assert names == ["srv__tool1", "srv__tool2", "srv__tool3"]


async def test_closing_while_still_connecting(tmp_path) -> None:
    script = tmp_path / "silent.py"
    script.write_text("import sys\nsys.stdin.read()\n")  # never answers initialize
    mgr = McpClientManager({"srv": McpServerConfig(command=sys.executable, args=[str(script)])})
    waiting = asyncio.create_task(mgr.connect("srv"))
    await asyncio.sleep(0.5)
    async with asyncio.timeout(10):
        await mgr.close_all()
        with pytest.raises(ConnectionError, match="was closed"):
            await waiting
