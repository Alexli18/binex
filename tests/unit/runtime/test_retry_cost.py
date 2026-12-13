"""Regression tests: every attempt's cost is recorded; one retry policy."""

from __future__ import annotations

import json
import uuid

import pytest

from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, ExecutionResult
from binex.models.task import RetryPolicy
from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


class _SchemaFlaky:
    """First answer violates the output schema, second one is valid."""

    def __init__(self, cost: float) -> None:
        self.calls = 0
        self.cost = cost

    async def execute(self, task, input_artifacts, trace_id):
        self.calls += 1
        content = json.dumps({"answer": 42}) if self.calls > 1 else "not json"
        return ExecutionResult(
            artifacts=[Artifact(
                id=f"art_{uuid.uuid4().hex[:8]}", run_id=task.run_id, type="result",
                content=content, lineage=Lineage(produced_by=task.node_id),
            )],
            cost=CostRecord(
                id=f"cost_{uuid.uuid4().hex[:8]}", run_id=task.run_id,
                task_id=task.node_id, cost=self.cost, source="llm_tokens",
            ),
        )

    async def cancel(self, task_id):
        pass

    async def health(self):
        return "alive"


class _AlwaysFails:
    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, task, input_artifacts, trace_id):
        self.calls += 1
        raise RuntimeError("boom")

    async def cancel(self, task_id):
        pass

    async def health(self):
        return "alive"


def _orch(adapter) -> tuple[Orchestrator, InMemoryExecutionStore]:
    es = InMemoryExecutionStore()
    orch = Orchestrator(
        artifact_store=InMemoryArtifactStore(), execution_store=es, interactive=False,
    )
    orch.dispatcher.register_adapter("mock://a", adapter)
    return orch, es


SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "integer"}},
    "required": ["answer"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [None, 10.0])
async def test_schema_retry_records_cost_of_discarded_attempt(budget):
    adapter = _SchemaFlaky(cost=0.10)
    orch, es = _orch(adapter)
    spec = WorkflowSpec(name="s", nodes={"n": NodeSpec(
        agent="mock://a", outputs=["o"], output_schema=SCHEMA, budget=budget,
        retry_policy=RetryPolicy(max_retries=2, backoff="fixed"),
    )})
    summary = await orch.run_workflow(spec)
    assert summary.status == "completed"
    assert adapter.calls == 2
    assert summary.total_cost == pytest.approx(0.20)


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [None, 10.0])
async def test_retry_count_is_the_same_with_or_without_node_budget(budget):
    adapter = _AlwaysFails()
    orch, _ = _orch(adapter)
    spec = WorkflowSpec(name="s", nodes={"n": NodeSpec(
        agent="mock://a", outputs=["o"], budget=budget,
        retry_policy=RetryPolicy(max_retries=3, backoff="fixed"),
    )})
    summary = await orch.run_workflow(spec)
    assert summary.status == "failed"
    assert adapter.calls == 3
