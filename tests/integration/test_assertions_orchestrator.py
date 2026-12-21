"""Integration: node assertions block the node and its dependents (issue #60)."""

from __future__ import annotations

import pytest

from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.models.task import TaskNode
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


def _make_handler(text: str):
    async def _handler(task: TaskNode, inputs: list[Artifact]) -> list[Artifact]:
        return [
            Artifact(
                id=f"art_{task.node_id}",
                run_id=task.run_id,
                type="result",
                content=text,
                lineage=Lineage(produced_by=task.node_id, derived_from=[]),
            )
        ]
    return _handler


def _orch(text: str) -> Orchestrator:
    orch = Orchestrator(
        artifact_store=InMemoryArtifactStore(),
        execution_store=InMemoryExecutionStore(),
    )
    orch.dispatcher.register_adapter(
        "local://echo", LocalPythonAdapter(handler=_make_handler(text))
    )
    return orch


@pytest.mark.asyncio
async def test_passing_assertion_completes() -> None:
    orch = _orch("the answer is 42")
    wf = {
        "name": "assert-pass",
        "nodes": {
            "n1": {
                "agent": "local://echo",
                "outputs": ["result"],
                "assertions": [{"contains": "42"}],
            },
        },
    }
    summary = await orch.run_workflow(wf)
    assert summary.status == "completed"
    assert summary.failed_nodes == 0


@pytest.mark.asyncio
async def test_failing_assertion_blocks_node() -> None:
    orch = _orch("no number here")
    wf = {
        "name": "assert-fail",
        "nodes": {
            "n1": {
                "agent": "local://echo",
                "outputs": ["result"],
                "assertions": [{"contains": "42"}],
            },
        },
    }
    summary = await orch.run_workflow(wf)
    assert summary.status != "completed"
    assert summary.failed_nodes == 1

    records = await orch.execution_store.list_records(summary.run_id)
    errors = [r.error for r in records if r.error]
    assert any("assertion failed" in e for e in errors)


@pytest.mark.asyncio
async def test_failing_assertion_blocks_dependents() -> None:
    orch = _orch("bad output")
    wf = {
        "name": "assert-blocks-downstream",
        "nodes": {
            "n1": {
                "agent": "local://echo",
                "outputs": ["result"],
                "assertions": [{"contains": "GOOD"}],
            },
            "n2": {
                "agent": "local://echo",
                "outputs": ["final"],
                "depends_on": ["n1"],
            },
        },
    }
    summary = await orch.run_workflow(wf)
    assert summary.status != "completed"
    # n1 failed; n2 must not have completed.
    assert summary.completed_nodes == 0


# ---------------------------------------------------------------------------
# #145: a judge that could not answer blocks the node as an *error*, not as a
# rejection. Only litellm.acompletion is stubbed; the judge itself is real.
# ---------------------------------------------------------------------------

def _judge_wf(name: str) -> dict:
    return {
        "name": name,
        "nodes": {
            "n1": {
                "agent": "local://echo",
                "outputs": ["result"],
                "assertions": [{"name": "polite", "judge": "must be polite"}],
            },
            "n2": {
                "agent": "local://echo",
                "outputs": ["final"],
                "depends_on": ["n1"],
            },
        },
    }


async def _node_errors(orch: Orchestrator, run_id: str) -> dict[str, str]:
    records = await orch.execution_store.list_records(run_id)
    return {r.task_id: r.error for r in records if r.error}


@pytest.mark.asyncio
async def test_judge_outage_blocks_node_as_assertion_error() -> None:
    from unittest.mock import AsyncMock, patch

    orch = _orch("hello there")
    with patch("litellm.acompletion", AsyncMock(side_effect=RuntimeError("503 upstream"))):
        summary = await orch.run_workflow(_judge_wf("judge-outage"))

    assert summary.status != "completed"
    assert summary.completed_nodes == 0  # n2 never ran
    errors = await _node_errors(orch, summary.run_id)
    assert errors["n1"].startswith("assertion error: ")
    assert "[error] judge error: RuntimeError: 503 upstream" in errors["n1"]
    assert "judge rejected" not in errors["n1"]


@pytest.mark.asyncio
async def test_judge_rejection_blocks_node_as_assertion_failed() -> None:
    from unittest.mock import AsyncMock, patch

    orch = _orch("go away")
    reply = {"choices": [{"message": {"content": "FAIL: rude"}}]}
    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        summary = await orch.run_workflow(_judge_wf("judge-reject"))

    assert summary.status != "completed"
    errors = await _node_errors(orch, summary.run_id)
    assert errors["n1"].startswith("assertion failed: ")
    assert "judge rejected: rude" in errors["n1"]


@pytest.mark.asyncio
async def test_judge_unknown_blocks_node_as_assertion_unknown() -> None:
    """#154: 'could not decide' blocks, under its own prefix."""
    from unittest.mock import AsyncMock, patch

    orch = _orch("hello there")
    reply = {"choices": [{"message": {"content": "UNKNOWN: no context given"}}]}
    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        summary = await orch.run_workflow(_judge_wf("judge-unknown"))

    assert summary.status != "completed" and summary.completed_nodes == 0
    errors = await _node_errors(orch, summary.run_id)
    assert errors["n1"] == (
        "assertion unknown: polite: [unknown] judge could not decide: no context given"
    )
