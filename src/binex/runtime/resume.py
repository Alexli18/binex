"""Resume engine — continue a failed/interrupted run from the point of failure.

Resume creates a new immutable child run linked to its parent via
``RunSummary.resumed_from``. Nodes that completed in the parent (and whose
definition is unchanged) are cached — their artifacts are reused so the budget
is not re-spent. Failed, timed-out, never-started, and orphaned-running nodes
are re-executed. See issue #54 for the full design.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

import yaml

from binex.graph.dag import DAG
from binex.models.artifact import Artifact
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus
from binex.models.workflow import WorkflowSpec
from binex.runtime.replay import (
    ImportedRunError,
    PreparedRun,
    ReplayEngine,
    ensure_replayable,
    node_definition_changed,
)
from binex.runtime.user_vars import MissingVariablesError, check_no_missing_vars

# Node statuses whose output can be reused (cached) on resume. Skipped nodes
# leave no execution record, so they fall through to re-run and are re-evaluated
# against their `when` condition in the resume loop.
_CACHEABLE = {TaskStatus.COMPLETED}
# Parent run statuses that require a warning before resuming (deliberate stop).
_INTENTIONAL_STOP = {"cancelled", "stopped"}


class ResumeError(Exception):
    """Raised when a run cannot be resumed.

    ``code`` tells the refusals apart; ``running`` and ``topology_changed`` can be
    overridden with ``force``.
    """

    def __init__(
        self, message: str, code: str = "refused", removed: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.removed = removed or []


@dataclass
class ResumeResult:
    """Outcome of a resume: the child run summary plus any user-facing warnings."""

    summary: RunSummary
    resumed_nodes: int
    cached_nodes: int
    warnings: list[str] = field(default_factory=list)


def _drifted(node_id: str, spec: WorkflowSpec, parent_spec: WorkflowSpec) -> bool:
    """True if *node_id*'s definition differs from the parent run's snapshot.

    A node missing from either side counts as drifted — it was added or removed,
    so there is no cached result to trust.
    """
    current, stored = spec.nodes.get(node_id), parent_spec.nodes.get(node_id)
    if current is None or stored is None:
        return True
    return node_definition_changed(current, stored)


def _node_statuses(
    spec: WorkflowSpec, records: list[ExecutionRecord],
) -> dict[str, TaskStatus]:
    """Per-node status of the parent run, as resume should see it.

    Dynamic fan-out records workers (``<node>::<item>``) and an aggregator
    (``<node>::aggregate``) that are not in the workflow file. They are folded
    into their foreach node — which counts as done only if its aggregator
    completed — instead of being mistaken for removed nodes.
    """
    foreach = {nid for nid, ns in spec.nodes.items() if ns.foreach}
    statuses: dict[str, TaskStatus] = {}
    aggregates: dict[str, TaskStatus] = {}
    for rec in records:
        owner, sep, rest = rec.task_id.partition("::")
        if sep and owner in foreach:
            if rest == "aggregate":
                aggregates[owner] = rec.status
            continue
        statuses[rec.task_id] = rec.status
    for nid in foreach:
        if nid in statuses:
            statuses[nid] = aggregates.get(nid, TaskStatus.FAILED)
    return statuses


class ResumeEngine(ReplayEngine):
    """Resumes a failed/interrupted run, reusing cached artifacts of done nodes."""

    async def resume(
        self,
        run_id: str,
        *,
        from_node: str | None = None,
        force: bool = False,
        spec: WorkflowSpec | None = None,
    ) -> ResumeResult:
        """Resume a run into a new child run; see :meth:`prepare_resume`."""
        prepared = await self.prepare_resume(
            run_id, from_node=from_node, force=force, spec=spec,
        )
        return ResumeResult(
            summary=await self._execute(prepared),
            resumed_nodes=prepared.resumed_nodes,
            cached_nodes=prepared.cached_nodes,
            warnings=prepared.warnings,
        )

    async def prepare_resume(
        self,
        run_id: str,
        *,
        from_node: str | None = None,
        force: bool = False,
        accept_running: bool = False,
        spec: WorkflowSpec | None = None,
        child_id: str | None = None,
    ) -> PreparedRun:
        """Validate the resume and store the child run without executing it.

        Args:
            run_id: The parent run to resume.
            from_node: Force re-execution starting at this node and everything
                downstream (overrides the status/drift-based partition).
            force: Override topology-drift and running-status refusals.
            accept_running: Override only the running-status refusal.
            spec: The workflow, if the caller has loaded it already; otherwise it
                is loaded from the parent's recorded path.
            child_id: Id for the new run; generated if omitted.

        Raises:
            ResumeError: If the run cannot be resumed.
        """
        parent = await self.execution_store.get_run(run_id)
        if parent is None:
            raise ResumeError(f"Run '{run_id}' not found", code="not_found")

        warnings = self._check_resumable(
            parent, force=force or accept_running,
        )

        spec = await self.restore_variables(
            run_id, spec if spec is not None else self._load_parent_spec(parent),
        )
        dag = DAG.from_workflow(spec)
        topo = dag.topological_order()

        parent_records = await self.execution_store.list_records(run_id)
        status_by_node = _node_statuses(spec, parent_records)

        self._check_topology_drift(spec, status_by_node, force=force)

        cached = await self._compute_cached_set(
            parent, spec, dag, topo, status_by_node, from_node,
        )
        re_run = set(spec.nodes) - cached
        if not re_run:
            raise ResumeError(
                f"Run '{run_id}' has no failed or pending nodes to resume."
            )

        parent_spec = await self.snapshot_spec(parent)
        try:
            check_no_missing_vars(spec, parent_spec, re_run)
        except MissingVariablesError as exc:
            raise ResumeError(str(exc)) from exc
        if parent_spec is not None:
            warnings += [
                f"Node '{nid}' differs from the one in run '{run_id}'; it runs as "
                "defined in the workflow file."
                for nid in topo
                if nid in re_run and nid in parent_spec.nodes
                and node_definition_changed(spec.nodes[nid], parent_spec.nodes[nid])
            ]

        return await self._store_child(
            parent, spec, topo, cached, re_run, warnings, child_id,
        )

    # ------------------------------------------------------------------
    # Guards
    # ------------------------------------------------------------------

    def _check_resumable(self, parent: RunSummary, *, force: bool) -> list[str]:
        """Validate the parent status; return warnings (raises if unresumable)."""
        try:
            ensure_replayable(parent, "resume")
        except ImportedRunError as exc:
            raise ResumeError(str(exc)) from exc
        status = parent.status
        if status == "completed":
            raise ResumeError(
                f"Run '{parent.run_id}' already completed — nothing to resume."
            )
        if status == "running" and not force:
            raise ResumeError(
                f"Run '{parent.run_id}' is still marked 'running'; it may be "
                "active in another process. Re-run with --force only if the "
                "process is confirmed dead.",
                code="running",
            )
        if status in _INTENTIONAL_STOP:
            return [
                f"Run '{parent.run_id}' was {status}; resuming on explicit request."
            ]
        return []

    def _load_parent_spec(self, parent: RunSummary) -> WorkflowSpec:
        """Load the workflow spec from the parent's recorded path."""
        from binex.workflow_spec.loader import load_workflow

        if not parent.workflow_path:
            raise ResumeError(
                f"Run '{parent.run_id}' has no recorded workflow_path; "
                "cannot resume."
            )
        try:
            return load_workflow(parent.workflow_path)
        except FileNotFoundError as exc:
            raise ResumeError(
                f"Workflow file '{parent.workflow_path}' not found; "
                "cannot resume."
            ) from exc

    def _check_topology_drift(
        self,
        spec: WorkflowSpec,
        status_by_node: dict[str, TaskStatus],
        *,
        force: bool,
    ) -> None:
        """Refuse if nodes the parent executed no longer exist in the spec."""
        removed = sorted(nid for nid in status_by_node if nid not in spec.nodes)
        if removed and not force:
            raise ResumeError(
                "Workflow topology changed since the run "
                f"(missing nodes: {', '.join(removed)}). "
                "Re-run with --force to override.",
                code="topology_changed", removed=removed,
            )

    # ------------------------------------------------------------------
    # Partitioning
    # ------------------------------------------------------------------

    async def _compute_cached_set(
        self,
        parent: RunSummary,
        spec: WorkflowSpec,
        dag: DAG,
        topo: list[str],
        status_by_node: dict[str, TaskStatus],
        from_node: str | None,
    ) -> set[str]:
        """Partition nodes into cached (reused) vs re-run, by status + drift."""
        parent_spec = await self.snapshot_spec(parent)

        cached: set[str] = set()
        for nid in topo:  # topological order → upstream decided before downstream
            if status_by_node.get(nid) not in _CACHEABLE:
                continue
            # Per-node drift: a changed definition must be re-run.
            if parent_spec is not None and _drifted(nid, spec, parent_spec):
                continue
            # A node can only be cached if its entire upstream is cached.
            if not dag.dependencies(nid).issubset(cached):
                continue
            cached.add(nid)

        # --from override: invalidate the node and everything downstream.
        if from_node is not None:
            if from_node not in spec.nodes:
                raise ResumeError(f"Node '{from_node}' not found in workflow")
            cached -= {from_node} | dag.descendants(from_node)

        return cached

    # ------------------------------------------------------------------
    # Child run
    # ------------------------------------------------------------------

    async def _store_child(
        self,
        parent: RunSummary,
        spec: WorkflowSpec,
        topo: list[str],
        cached: set[str],
        re_run: set[str],
        warnings: list[str],
        child_id: str | None,
    ) -> PreparedRun:
        """Create the child run and copy the cached steps into it."""
        child_id = child_id or f"run_{uuid.uuid4().hex[:12]}"
        trace_id = f"trace_{uuid.uuid4().hex[:12]}"

        # Cumulative budget: parent.total_cost is already cumulative-to-parent.
        prior_cost = parent.total_cost

        workflow_yaml = yaml.dump(
            spec.model_dump(exclude={"source_path"}), sort_keys=True,
        )
        workflow_hash = await self.execution_store.store_workflow_snapshot(
            workflow_yaml, version=spec.version,
        )

        summary = RunSummary(
            run_id=child_id,
            workflow_name=spec.name,
            workflow_path=spec.source_path or parent.workflow_path,
            workflow_hash=workflow_hash,
            status="running",
            total_nodes=len(spec.nodes),
            resumed_from=parent.run_id,
        )
        await self.execution_store.create_run(summary)

        node_artifacts: dict[str, list[Artifact]] = {}
        await self._cache_upstream_steps(
            parent.run_id, child_id, trace_id, topo, cached, node_artifacts,
            foreach_nodes={n for n, ns in spec.nodes.items() if ns.foreach},
        )

        # Budget is cumulative across the resume lineage.
        return PreparedRun(
            run_id=child_id,
            spec=spec,
            seeded=node_artifacts,
            prior_cost=prior_cost,
            resumed_nodes=len(re_run),
            cached_nodes=len(cached),
            warnings=warnings,
        )
