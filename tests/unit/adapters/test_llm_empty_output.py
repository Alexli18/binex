"""#157: an llm:// node whose model returns no content fails, and its spend is
still recorded.

Found in a live run: a reasoning model spent its whole max_tokens on reasoning,
returned content=None with finish_reason="length", and the node was marked
completed with a null artifact.
"""

from __future__ import annotations

from unittest.mock import patch

import litellm
import pytest

from binex.adapters.base import ChargedAdapterError
from binex.adapters.llm import EmptyModelOutputError, LLMAdapter
from binex.models.cost import CostRecord, ExecutionResult
from binex.models.task import TaskNode
from binex.runtime.dispatcher import Dispatcher

_real = litellm.acompletion
MODEL = "gpt-4o-mini"  # priced, so the spend is non-zero


def _empty_response(content, finish_reason: str):
    return litellm.ModelResponse(
        model=MODEL,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content},
                  "finish_reason": finish_reason}],
        usage={"prompt_tokens": 20, "completion_tokens": 80, "total_tokens": 100},
    )


def _task() -> TaskNode:
    return TaskNode(id="t1", node_id="writer", run_id="r1", agent=f"llm://{MODEL}",
                    system_prompt="Say something.")


def _calls(response):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        if callable(response):
            return await response(**kwargs)
        return response

    return fake, calls


@pytest.mark.asyncio
async def test_none_content_at_token_limit_fails_with_a_hint_and_its_cost() -> None:
    fake, calls = _calls(_empty_response(None, "length"))
    with patch("litellm.acompletion", fake):
        with pytest.raises(EmptyModelOutputError) as info:
            await LLMAdapter(MODEL).execute(_task(), [], "trace")

    err = info.value
    assert isinstance(err, ChargedAdapterError)
    assert str(err) == (
        "model returned no content (finish_reason: length — the token limit was "
        "reached; raise max_tokens)"
    )
    assert err.cost is not None and err.cost.cost > 0
    assert err.cost.task_id == "writer"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_blank_content_with_stop_fails_too() -> None:
    fake, _ = _calls(_empty_response("   \n", "stop"))
    with patch("litellm.acompletion", fake):
        with pytest.raises(EmptyModelOutputError, match=r"\(finish_reason: stop\)$"):
            await LLMAdapter(MODEL).execute(_task(), [], "trace")


@pytest.mark.asyncio
async def test_real_content_still_passes() -> None:
    async def reply(**kwargs):
        return await _real(**kwargs, mock_response="The sky is blue.")

    fake, _ = _calls(reply)
    with patch("litellm.acompletion", fake):
        result = await LLMAdapter(MODEL).execute(_task(), [], "trace")
    assert result.artifacts[0].content == "The sky is blue."


@pytest.mark.asyncio
async def test_empty_streamed_reply_fails_without_a_second_paid_call() -> None:
    """The streaming path used to fall back to a non-streaming call on any error;
    an empty reply must not be paid for twice."""
    async def reply(**kwargs):
        return await _real(**kwargs, mock_response="")

    fake, calls = _calls(reply)
    with patch("litellm.acompletion", fake):
        with pytest.raises(EmptyModelOutputError):
            await LLMAdapter(MODEL).execute(_task(), [], "trace", stream=True)
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Dispatcher: the spend of a charged failure reaches on_cost, every attempt.
# ---------------------------------------------------------------------------

class _ChargedAdapter:
    supports_streaming = False
    supports_progress = False

    def __init__(self) -> None:
        self.attempts = 0

    async def execute(self, task, input_artifacts, trace_id, **kw) -> ExecutionResult:
        self.attempts += 1
        raise ChargedAdapterError(
            "empty",
            cost=CostRecord(id=f"c{self.attempts}", run_id="r1", task_id="writer",
                            cost=0.01, source="llm_tokens"),
        )

    async def cancel(self, task_id: str) -> None:  # pragma: no cover
        return None

    async def health(self):  # pragma: no cover
        return None


@pytest.mark.asyncio
async def test_dispatcher_records_the_cost_of_every_charged_failure() -> None:
    from binex.models.task import RetryPolicy

    adapter = _ChargedAdapter()
    dispatcher = Dispatcher()
    dispatcher.register_adapter(f"llm://{MODEL}", adapter)
    task = _task()
    task.retry_policy = RetryPolicy(max_retries=2, backoff="fixed")
    recorded: list[CostRecord] = []

    async def on_cost(rec: CostRecord) -> None:
        recorded.append(rec)

    with patch("binex.runtime.dispatcher._backoff_delay", return_value=0):
        with pytest.raises(ChargedAdapterError):
            await dispatcher.dispatch(task, [], "trace", on_cost=on_cost)

    assert adapter.attempts == 2
    assert [r.id for r in recorded] == ["c1", "c2"]
