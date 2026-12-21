"""#166: synchronous tools run off the event loop (unless @tool(inline=True)).

A sync tool used to run inside the coroutine: shell_command (up to 30 s),
read_file, fetch_url... froze every other node, judge call and SSE event.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from binex.tools import ToolDefinition, run_tool_call, tool
from binex.tools._core import build_tool_schema, resolve_tools


def _definition(func) -> ToolDefinition:
    from binex.tools._core import tool_definition_from_function

    return tool_definition_from_function(func)


@pytest.mark.asyncio
async def test_sync_tool_does_not_block_the_event_loop() -> None:
    def slow() -> str:
        time.sleep(0.5)
        return "done"

    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.02)
            ticks += 1

    task = asyncio.create_task(ticker())
    try:
        outcome = await run_tool_call(_definition(slow), {})
    finally:
        task.cancel()
    assert outcome.result == "done"
    assert ticks >= 10  # the loop kept running while the tool slept (0 before #166)


@pytest.mark.asyncio
async def test_sync_tool_runs_in_a_worker_thread() -> None:
    seen: list[int] = []

    def where() -> str:
        seen.append(threading.get_ident())
        return "ok"

    await run_tool_call(_definition(where), {})
    assert seen and seen[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_inline_tool_stays_on_the_event_loop_thread() -> None:
    seen: list[int] = []

    @tool(inline=True)
    def where() -> str:
        """Report the thread."""
        seen.append(threading.get_ident())
        return "ok"

    definition = _definition(where)
    assert definition.inline is True
    await run_tool_call(definition, {})
    assert seen == [threading.get_ident()]


@pytest.mark.asyncio
async def test_async_tool_is_awaited_on_the_loop() -> None:
    seen: list[int] = []

    async def where() -> str:
        seen.append(threading.get_ident())
        return "ok"

    definition = _definition(where)
    assert definition.is_async is True
    await run_tool_call(definition, {})
    assert seen == [threading.get_ident()]


@pytest.mark.asyncio
async def test_exception_in_a_threaded_tool_is_reported() -> None:
    def broken() -> str:
        raise ValueError("bad input")

    outcome = await run_tool_call(_definition(broken), {})
    assert outcome.error == "ValueError: bad input"


def test_inline_flag_does_not_leak_into_the_schema() -> None:
    @tool(inline=True, description="d")
    def f(x: str) -> str:
        return x

    assert "inline" not in str(build_tool_schema(f))


@pytest.mark.asyncio
async def test_builtin_shell_command_runs_off_the_loop(monkeypatch) -> None:
    monkeypatch.setenv("BINEX_SHELL_ALLOW", "sleep")  # not in the default allowlist
    [shell] = resolve_tools(["builtin://shell_command"])
    assert shell.inline is False and shell.is_async is False
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.02)
            ticks += 1

    task = asyncio.create_task(ticker())
    try:
        outcome = await run_tool_call(shell, {"command": "sleep 0.4"})
    finally:
        task.cancel()
    assert outcome.error is None and "not allowed" not in outcome.result, outcome.result
    assert ticks >= 8
