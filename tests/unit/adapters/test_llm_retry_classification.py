"""Regression tests: only transient LLM errors are retried; malformed tool
arguments go back to the model instead of silently becoming {}."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from binex.adapters import llm as llm_mod
from binex.adapters.llm import LLMAdapter


class _HTTPError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"http {status_code}")
        self.status_code = status_code


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_non_transient_errors_are_not_retried(status):
    call = AsyncMock(side_effect=_HTTPError(status))
    with patch.object(llm_mod.litellm, "acompletion", call), \
         patch.object(llm_mod, "RETRY_BACKOFF", 0):
        with pytest.raises(_HTTPError):
            await LLMAdapter._completion_with_retry(model="m", messages=[])
    assert call.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_transient_errors_are_retried(status):
    call = AsyncMock(side_effect=[_HTTPError(status), SimpleNamespace(ok=True)])
    with patch.object(llm_mod.litellm, "acompletion", call), \
         patch.object(llm_mod, "RETRY_BACKOFF", 0):
        result = await LLMAdapter._completion_with_retry(model="m", messages=[])
    assert result.ok is True
    assert call.await_count == 2


def _tool_message(arguments: str):
    fn = SimpleNamespace(name="add", arguments=arguments)
    call = SimpleNamespace(id="call_1", function=fn)
    msg = SimpleNamespace(tool_calls=[call])
    msg.model_dump = lambda: {"role": "assistant", "tool_calls": []}
    return msg


@pytest.mark.asyncio
async def test_malformed_tool_arguments_are_reported_to_the_model():
    adapter = LLMAdapter(model="m")
    tool = SimpleNamespace(name="add")
    final = SimpleNamespace(tool_calls=None)
    response = SimpleNamespace(choices=[SimpleNamespace(message=final)])
    executed = AsyncMock(return_value="3")

    with patch.object(llm_mod, "run_tool_call", executed), \
         patch.object(LLMAdapter, "_completion_with_retry", AsyncMock(return_value=response)):
        messages: list[dict] = []
        calls: list[dict] = []
        await adapter._run_tool_loop(
            messages, {"messages": messages}, _tool_message("{not json"), [tool], 3,
            [], calls,
        )

    executed.assert_not_awaited()
    # #155: the bad call is recorded, with no arguments and the parse error.
    assert calls[0]["name"] == "add" and calls[0]["arguments"] is None
    assert calls[0]["error"].startswith("invalid JSON arguments")
    tool_reply = next(m for m in messages if m.get("role") == "tool")
    assert "invalid" in tool_reply["content"].lower()
    assert "add" in tool_reply["content"]


@pytest.mark.asyncio
async def test_retry_warnings_never_touch_stdout(capsys):
    # stdout is the JSON-RPC channel under `binex mcp serve`.
    call = AsyncMock(side_effect=[_HTTPError(429), SimpleNamespace(ok=True)])
    with patch.object(llm_mod.litellm, "acompletion", call), \
         patch.object(llm_mod, "RETRY_BACKOFF", 0):
        await LLMAdapter._completion_with_retry(model="m", messages=[])
    assert capsys.readouterr().out == ""
