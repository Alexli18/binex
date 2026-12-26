"""Shared node execution helpers for orchestrator and replay."""

from __future__ import annotations

import time
import uuid
from typing import Any

from binex.graph.dag import DAG
from binex.models.artifact import Artifact
from binex.models.assertion import AssertionResult
from binex.models.execution import ExecutionRecord
from binex.models.task import TaskStatus
from binex.stores.execution_store import ExecutionStore


def now_ms() -> int:
    """Current monotonic time in milliseconds."""
    return int(time.monotonic() * 1000)


def collect_input_artifacts(
    dag: DAG,
    node_id: str,
    node_artifacts: dict[str, list[Artifact]],
    extra: list[Artifact] | None = None,
) -> list[Artifact]:
    """Collect input artifacts from upstream dependencies, in ``depends_on`` order."""
    inputs: list[Artifact] = []
    for dep_id in dag.ordered_dependencies(node_id):
        inputs.extend(node_artifacts.get(dep_id, []))
    if extra:
        inputs.extend(extra)
    return inputs


def with_unused_ids(
    artifacts: list[Artifact], used: set[str], inputs: list[Artifact],
) -> list[Artifact]:
    """*artifacts* of a node, renamed if the node already used their ids in this run.

    Some adapters name an artifact after its node, and the next round of a loop
    must not overwrite the last one (#235): ``x`` is followed by ``x-r2``, ``x-r3``.
    """
    renamed: dict[str, str] = {}
    for artifact in artifacts:
        if artifact.id in used:
            number = 2
            while f"{artifact.id}-r{number}" in used:
                number += 1
            renamed[artifact.id] = f"{artifact.id}-r{number}"
    if not renamed:
        return artifacts
    # An output may be derived from another output of this round. An id that is
    # also an input means that input: the previous round.
    input_ids = {a.id for a in inputs}
    return [
        a.model_copy(update={
            "id": renamed.get(a.id, a.id),
            "lineage": a.lineage.model_copy(update={"derived_from": [
                ref if ref in input_ids else renamed.get(ref, ref)
                for ref in a.lineage.derived_from
            ]}),
        })
        for a in artifacts
    ]


async def record_execution(
    execution_store: ExecutionStore,
    *,
    run_id: str,
    node_id: str,
    agent_id: str,
    status: TaskStatus,
    input_artifacts: list[Artifact],
    output_artifacts: list[Artifact],
    latency_ms: int,
    trace_id: str,
    error: str | None,
    requested_model: str | None = None,
    actual_model: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    assertions: list[AssertionResult] | None = None,
    output_run_id: str | None = None,
) -> None:
    """Create and store an ExecutionRecord."""
    record = ExecutionRecord(
        id=f"rec_{uuid.uuid4().hex[:12]}",
        run_id=run_id,
        task_id=node_id,
        agent_id=agent_id,
        status=status,
        input_artifact_refs=[a.id for a in input_artifacts],
        output_artifact_refs=[a.id for a in output_artifacts],
        output_run_id=output_run_id,
        latency_ms=latency_ms,
        trace_id=trace_id,
        error=error,
        requested_model=requested_model,
        actual_model=actual_model,
        model=actual_model,
        tool_calls=tool_calls,
        assertions=assertions,
    )
    await execution_store.record(record)


def reused_assertions(record: ExecutionRecord) -> list[AssertionResult] | None:
    """Results of *record* for an execution that reuses its output (#181).

    Marked with the run that really checked them, also through a chain of reuse.
    """
    if record.assertions is None:
        return None
    return [
        a.model_copy(update={"reused_from": a.reused_from or record.run_id})
        for a in record.assertions
    ]


def reused_tool_calls(
    calls: list[dict[str, Any]] | None, run_id: str,
) -> list[dict[str, Any]] | None:
    """*calls* of run *run_id* for an execution that reuses its output (#223).

    Each is a copy marked with the run that really made the call, also through a
    chain of reuse. None stays None: no calls, or a run older than the record.
    """
    if calls is None:
        return None
    return [{**c, "reused_from": c.get("reused_from") or run_id} for c in calls]
