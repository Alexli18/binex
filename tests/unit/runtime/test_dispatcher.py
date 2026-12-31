"""Tests for task dispatcher."""

from __future__ import annotations

import pytest

from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.models.task import RetryPolicy, TaskNode
from binex.runtime.dispatcher import Dispatcher


def _make_task(**kwargs) -> TaskNode:
    defaults = {
        "id": "task-1",
        "run_id": "run-1",
        "node_id": "node-1",
        "agent": "local://echo",
        "retry_policy": RetryPolicy(max_retries=1),
        "deadline_ms": 5000,
    }
    defaults.update(kwargs)
    return TaskNode(**defaults)


def _make_artifact(id: str = "art-1") -> Artifact:
    return Artifact(
        id=id, run_id="run-1", type="text", content="data",
        lineage=Lineage(produced_by="node-0"),
    )


@pytest.mark.asyncio
async def test_dispatch_success() -> None:
    output = [_make_artifact("out-1")]

    async def handler(task, inputs):
        return output

    adapter = LocalPythonAdapter(handler=handler)
    dispatcher = Dispatcher()
    dispatcher.register_adapter("local://echo", adapter)

    task = _make_task()
    result = await dispatcher.dispatch(task, [_make_artifact()], "trace-1")
    assert result.artifacts == output


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [1, 3])
async def test_dispatch_retry_on_failure(start: int) -> None:
    calls: list[TaskNode] = []

    async def handler(task, inputs):
        calls.append(task)
        if len(calls) == 1:
            raise RuntimeError("transient error")
        return [_make_artifact("out-1")]

    adapter = LocalPythonAdapter(handler=handler)
    dispatcher = Dispatcher()
    dispatcher.register_adapter("local://echo", adapter)

    task = _make_task(attempt=start, retry_policy=RetryPolicy(max_retries=2, backoff="fixed"))
    result = await dispatcher.dispatch(task, [], "trace-1")
    assert len(result.artifacts) == 1
    assert [call.attempt for call in calls] == [start, start + 1]
    assert [call.id for call in calls] == [task.id, task.id]
    assert task.attempt == start


@pytest.mark.asyncio
async def test_dispatch_exhausts_retries() -> None:
    async def handler(task, inputs):
        raise RuntimeError("permanent error")

    adapter = LocalPythonAdapter(handler=handler)
    dispatcher = Dispatcher()
    dispatcher.register_adapter("local://echo", adapter)

    task = _make_task(retry_policy=RetryPolicy(max_retries=2, backoff="fixed"))
    with pytest.raises(RuntimeError, match="permanent error"):
        await dispatcher.dispatch(task, [], "trace-1")


@pytest.mark.asyncio
async def test_dispatch_timeout() -> None:
    import asyncio

    async def slow_handler(task, inputs):
        await asyncio.sleep(10)
        return []

    adapter = LocalPythonAdapter(handler=slow_handler)
    dispatcher = Dispatcher()
    dispatcher.register_adapter("local://echo", adapter)

    task = _make_task(deadline_ms=100)
    with pytest.raises(asyncio.TimeoutError):
        await dispatcher.dispatch(task, [], "trace-1")


@pytest.mark.asyncio
async def test_dispatch_unknown_adapter() -> None:
    dispatcher = Dispatcher()
    task = _make_task(agent="unknown://agent")
    with pytest.raises(KeyError, match="unknown://agent"):
        await dispatcher.dispatch(task, [], "trace-1")


class _StreamingPluginAdapter:
    """A third-party adapter that opts into streaming via the protocol flag."""

    supports_streaming = True

    def __init__(self) -> None:
        self.kwargs: dict = {}

    async def execute(self, task, input_artifacts, trace_id, **kwargs):
        self.kwargs = kwargs
        return []

    async def cancel(self, task_id):
        pass

    async def health(self):
        return "alive"


@pytest.mark.asyncio
async def test_streaming_is_offered_to_any_adapter_that_declares_support():
    from binex.models.task import TaskNode
    from binex.runtime.dispatcher import Dispatcher

    d = Dispatcher()
    adapter = _StreamingPluginAdapter()
    d.register_adapter("plugin://x", adapter)
    task = TaskNode(id="t", run_id="r", node_id="n", agent="plugin://x")
    chunks: list[str] = []
    await d.dispatch(task, [], "trace", stream=True, stream_callback=chunks.append)
    assert adapter.kwargs.get("stream") is True
    assert adapter.kwargs.get("stream_callback") == chunks.append


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_retries", "attempts"), [(0, 1), (1, 1), (2, 2)])
async def test_max_retries_is_the_number_of_attempts_and_at_least_one(
    max_retries: int, attempts: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def handler(task, inputs):
        nonlocal calls
        calls += 1
        raise RuntimeError("real error")

    monkeypatch.setattr("binex.runtime.dispatcher._backoff_delay", lambda *_: 0)
    dispatcher = Dispatcher()
    dispatcher.register_adapter("local://echo", LocalPythonAdapter(handler=handler))
    task = _make_task(retry_policy=RetryPolicy(max_retries=max_retries))
    with pytest.raises(RuntimeError, match="real error"):
        await dispatcher.dispatch(task, [], "trace-1")
    assert calls == attempts


def test_negative_max_retries_is_refused_when_the_workflow_loads() -> None:
    from binex.workflow_spec.loader import load_workflow_from_string

    with pytest.raises(ValueError, match="max_retries"):
        load_workflow_from_string(
            "name: w\nnodes:\n  a:\n    agent: local://echo\n    outputs: [o]\n"
            "    retry_policy: {max_retries: -1}\n",
        )
