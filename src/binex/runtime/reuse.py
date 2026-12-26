"""What a replay or resume takes over from an earlier run.

The state of a run is more than the outputs of its finished nodes: a loop may be
half done (#256), the spend counts toward the budget (#260), and the nodes may
have left files in the workspace (#258).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from binex.graph.dag import DAG
from binex.models.artifact import Artifact
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus
from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime.back_edge import evaluate_when
from binex.runtime.foreach import aggregator_node_id
from binex.runtime.pattern_loop import is_last_round, pattern_loop
from binex.runtime.workspace import RestorePoint, find_restore_point
from binex.stores.execution_store import ExecutionStore
from binex.stores.run_artifacts import RunArtifacts


@dataclass
class ReusedState:
    """The state a run starts from instead of from nothing."""

    outputs: dict[str, list[Artifact]] = field(default_factory=dict)
    prior_cost: float = 0.0
    # node with a back-edge -> how often its loop has been repeated already
    rounds: dict[str, int] = field(default_factory=dict)
    # Reused nodes whose reply asked for another round that never finished
    open_loops: list[str] = field(default_factory=list)
    workspace: RestorePoint | None = None


def latest_records(
    spec: WorkflowSpec, records: Iterable[ExecutionRecord],
) -> dict[str, ExecutionRecord]:
    """The last record of every node.

    Dynamic fan-out records workers (``<node>::<item>``) and an aggregator
    (``<node>::aggregate``) that are not in the workflow file. They are folded
    into one record of their foreach node, with the output its dependents
    consumed; it counts as done only if the aggregator completed.
    """
    foreach = {nid for nid, node in spec.nodes.items() if node.foreach}
    latest: dict[str, ExecutionRecord] = {}
    aggregates: dict[str, ExecutionRecord] = {}
    for rec in records:
        owner, sep, _ = rec.task_id.partition("::")
        if sep and owner in foreach:
            if rec.task_id == aggregator_node_id(owner):
                aggregates[owner] = rec
            continue
        latest[rec.task_id] = rec
        aggregates.pop(rec.task_id, None)  # of the previous expansion
    for nid in foreach & latest.keys():
        template, aggregate = latest[nid], aggregates.get(nid)
        if aggregate is not None:
            latest[nid] = aggregate.model_copy(
                update={"input_artifact_refs": template.input_artifact_refs},
            )
        elif not template.output_artifact_refs:  # reused ones have the output
            latest[nid] = template.model_copy(update={"status": TaskStatus.FAILED})
    return latest


def is_stale(
    node_id: str, spec: WorkflowSpec, dag: DAG, latest: dict[str, ExecutionRecord],
) -> bool:
    """Did *node_id* run on inputs that have been produced anew since (#256)?"""
    record = latest[node_id]
    if spec.nodes[node_id].foreach and not record.input_artifact_refs:
        return False  # recorded before 0.11.3: unknown
    seen = set(record.input_artifact_refs)
    return any(
        not seen.issuperset(latest[dep].output_artifact_refs)
        for dep in dag.dependencies(node_id) if dep in latest
    )


async def _executions(
    store: ExecutionStore, run: RunSummary, node_id: str,
) -> list[ExecutionRecord]:
    """Completed executions of *node_id* in *run* and the runs it continues."""
    own = [
        r for r in await store.list_records(run.run_id)
        if r.task_id == node_id and r.status == TaskStatus.COMPLETED
    ]
    parent_id = run.resumed_from or run.forked_from
    parent = await store.get_run(parent_id) if parent_id else None
    if parent is None:
        return own
    earlier = await _executions(store, parent, node_id)
    copied = bool(
        own and earlier
        and own[0].output_artifact_refs == earlier[-1].output_artifact_refs
    )
    if copied:
        return earlier + own[1:]
    return earlier + own if run.resumed_from else own


def _loop_ended(node: NodeSpec, node_id: str, repeats: int, reply: list[Artifact]) -> bool:
    """Was this the last round, given how often the loop had been repeated?"""
    if node.back_edge is None or repeats >= node.back_edge.max_iterations:
        return True
    if pattern_loop(node) is not None:
        # The last step records the pattern's result in place of its own reply
        return is_last_round(node, repeats, reply) or any(
            "review" in (a.metadata or {}) for a in reply
        )
    return not evaluate_when(node.back_edge.when, {node_id: reply})


async def loop_state(
    store: ExecutionStore, artifacts: RunArtifacts, run: RunSummary,
    spec: WorkflowSpec, dag: DAG, latest: dict[str, ExecutionRecord],
    reused: set[str],
) -> tuple[dict[str, int], list[str]]:
    """How far the loops of *run* got: ``(rounds, open_loops)`` of ReusedState."""
    rounds: dict[str, int] = {}
    open_loops: list[str] = []
    for node_id in dag.topological_order():
        node = spec.nodes[node_id]
        if node.back_edge is None:
            continue
        repeats, ended = -1, True
        for record in await _executions(store, run, node_id):
            # A pattern starts to count anew when an outer loop repeats it
            repeats = 0 if ended and pattern_loop(node) is not None else repeats + 1
            ended = _loop_ended(node, node_id, repeats, await artifacts.outputs(record))
        if node_id not in reused:
            if pattern_loop(node) is None or not ended:
                rounds[node_id] = repeats + 1
            continue
        rounds[node_id] = repeats
        output = set(latest[node_id].output_artifact_refs)
        left = any(
            output.intersection(latest[dep].input_artifact_refs)
            for dep in dag.dependents(node_id) if dep in latest
        )
        if not ended and not left:
            open_loops.append(node_id)
    return rounds, open_loops


async def spent_in_lineage(store: ExecutionStore, run: RunSummary) -> float:
    """Spend of *run* and the runs it resumed, from the cost records.

    ``total_cost`` is stored when a run ends, so a killed run has none (#260).
    """
    spent = (await store.get_run_cost_summary(run.run_id)).total_cost
    parent = await store.get_run(run.resumed_from) if run.resumed_from else None
    if parent is not None:
        spent += await spent_in_lineage(store, parent)
    return max(spent, run.total_cost)


def workspace_state(
    run_id: str, spec: WorkflowSpec, reused: set[str],
) -> RestorePoint | None:
    """The files that *reused* nodes left in the workspace of the run.

    Raises:
        WorkspaceError: They wrote files, but the workspace is gone.
    """
    if spec.workspace is None:
        return None
    writers = {nid for nid in reused if spec.nodes[nid].workspace == "write"}
    return find_restore_point(run_id, writers) if writers else None


__all__ = [
    "ReusedState",
    "is_stale",
    "latest_records",
    "loop_state",
    "spent_in_lineage",
    "workspace_state",
]
