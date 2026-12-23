"""Replay engine — create new run from existing, reusing cached upstream artifacts."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import yaml

from binex.graph.dag import DAG
from binex.models.artifact import Artifact
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus
from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime._node_executor import reused_assertions, reused_tool_calls
from binex.runtime.dispatcher import Dispatcher
from binex.runtime.user_vars import (
    check_no_missing_vars,
    restore_user_vars,
    substitute_text,
)
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore

if TYPE_CHECKING:
    from binex.runtime.orchestrator import Orchestrator


class ImportedRunError(ValueError):
    """Raised when an operation is not supported for OTel-imported runs."""


class MissingArtifactsError(ValueError):
    """The output of a node to reuse is not stored any more."""

    def __init__(self, nodes: list[str], run_id: str) -> None:
        self.nodes = nodes
        super().__init__(
            f"Cannot reuse {', '.join(repr(n) for n in nodes)} from run '{run_id}': "
            "the output is no longer stored. Start from an earlier node to run it again."
        )


class WorkflowDriftError(ValueError):
    """Raised when a node replay would cache has changed since the original run.

    Replay reuses every node before ``from_step`` verbatim. If one of those node
    definitions was edited in the workflow file since the original run, its
    cached artifact is stale relative to the file — the replay would silently mix
    old outputs with a new workflow. Callers that accept that pass ``allow_drift``.
    """

    def __init__(self, drifted: list[str], original_run_id: str) -> None:
        self.drifted = drifted
        self.original_run_id = original_run_id
        names = ", ".join(f"'{n}'" for n in drifted)
        plural = "s" if len(drifted) > 1 else ""
        super().__init__(
            f"Cached upstream node{plural} {names} changed since run "
            f"'{original_run_id}' (agent, prompt, inputs, config, tools, or "
            f"dependencies). The cached output is stale relative to the workflow "
            f"file. Replay from an earlier step to re-execute the changed "
            f"node{plural}, or pass --allow-drift to reuse the cached output "
            f"knowingly."
        )


# ``${user.x}`` placeholders are substituted at load time, so a stored snapshot
# holds the resolved value while the workflow file still holds the template.
_USER_VAR_RE = re.compile(r"\$\{user\.[^}]*\}")


def _comparable_inputs(
    current: dict[str, Any], stored: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Drop input keys the current spec binds from a ``${user.*}`` variable.

    Those keys hold a template in the workflow file and the substituted value in
    a stored snapshot — comparing them would report drift for every run that
    used ``--var``. Replay and resume put the original values back first
    (``restore_variables``); this covers the values that could not be recovered.
    The binding is a run parameter, not a node definition.
    Every other key (literals, ``${node.*}`` references) is compared normally.
    """
    unbound = {
        key for key, value in current.items()
        if isinstance(value, str) and _USER_VAR_RE.search(value)
    }
    return (
        {k: v for k, v in current.items() if k not in unbound},
        {k: v for k, v in stored.items() if k not in unbound},
    )


def node_definition_changed(current: NodeSpec, stored: NodeSpec) -> bool:
    """True if *current* differs from the *stored* (snapshotted) definition.

    Compares the fields that determine a node's output, tolerating only the
    load-time ``${user.*}`` substitution described in :func:`_comparable_inputs`.
    """
    if (
        current.agent != stored.agent
        or current.system_prompt != stored.system_prompt
        or current.config != stored.config
        or current.tools != stored.tools
        or sorted(current.depends_on) != sorted(stored.depends_on)
    ):
        return True
    cur_inputs, stored_inputs = _comparable_inputs(current.inputs, stored.inputs)
    return cur_inputs != stored_inputs


def ensure_replayable(run: RunSummary, operation: str = "replay") -> None:
    """Raise ``ImportedRunError`` if *run* was imported from an external trace.

    This is the single gate applied by all replay/bisect paths (CLI, REST,
    MCP) so the check is never accidentally omitted.

    Args:
        run: The run summary to check.
        operation: Human-readable operation name used in the error message.

    Raises:
        ImportedRunError: When ``run.source`` indicates an imported run.
    """
    if run.source and run.source.startswith("otel"):
        raise ImportedRunError(
            f"Run '{run.run_id}' was imported from an external trace and cannot be "
            f"used for {operation}. "
            "Replay and bisect require runs that were executed natively by Binex."
        )


@dataclass
class PreparedRun:
    """A child run that is stored and ready to execute.

    Preparing is separate from executing so that a server can answer with the
    new run id, or a refusal, before the work starts.
    """

    run_id: str
    spec: WorkflowSpec
    seeded: dict[str, list[Artifact]]
    prior_cost: float = 0.0
    resumed_nodes: int = 0
    cached_nodes: int = 0
    warnings: list[str] = field(default_factory=list)


class ReplayEngine:
    """Replays a run from a specific step, reusing cached upstream artifacts."""

    def __init__(
        self,
        execution_store: ExecutionStore,
        artifact_store: ArtifactStore,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        self.execution_store = execution_store
        self.artifact_store = artifact_store
        self.dispatcher = dispatcher or Dispatcher()
        self._variables: dict[str, str] = {}

    async def restore_variables(
        self, run_id: str, spec: WorkflowSpec,
        variables: dict[str, str] | None = None,
    ) -> WorkflowSpec:
        """*spec* with the ``${user.*}`` values the run *run_id* was given.

        Call it before registering adapters: an agent or its config may contain
        variables too. Explicit *variables* win over the recovered ones.
        """
        run = await self.execution_store.get_run(run_id)
        stored = await self.snapshot_spec(run) if run is not None else None
        spec, self._variables = restore_user_vars(
            spec, stored, {**self._variables, **(variables or {})},
        )
        return spec

    async def original_variables(self, run_id: str, spec: WorkflowSpec) -> dict[str, str]:
        """The ``${user.*}`` values of *run_id*, as far as they can be recovered."""
        await self.restore_variables(run_id, spec)
        return dict(self._variables)

    async def _load_reused(
        self,
        original: RunSummary,
        cached_steps: set[str],
        spec: WorkflowSpec,
    ) -> dict[str, tuple[ExecutionRecord, list[Artifact]]]:
        """Record and output of every step to reuse from the run *original*.

        A cached foreach template is seeded with its aggregator's output — that
        is what its dependents consumed in the original run.

        Raises:
            MissingArtifactsError: An output is not stored any more. Call this
                before creating the new run, so that a refusal leaves none behind.
        """
        by_task = {
            r.task_id: r
            for r in await self.execution_store.list_records(original.run_id)
        }
        records: dict[str, ExecutionRecord] = {}
        for step in cached_steps:
            source = f"{step}::aggregate" if spec.nodes[step].foreach else step
            if source in by_task:
                records[step] = by_task[source]

        found = await self._find_artifacts(
            original, {ref for rec in records.values() for ref in rec.output_artifact_refs},
        )
        missing = sorted(
            step for step, rec in records.items()
            if any(ref not in found for ref in rec.output_artifact_refs)
        )
        if missing:
            raise MissingArtifactsError(missing, original.run_id)
        return {
            step: (rec, [found[ref] for ref in rec.output_artifact_refs])
            for step, rec in records.items()
        }

    async def _find_artifacts(
        self, run: RunSummary, wanted: set[str],
    ) -> dict[str, Artifact]:
        """Artifacts *run* refers to: its own and those it took from other runs (#227).

        The runs it was replayed or resumed from are searched first, nearest
        first: some adapters give every run the same artifact ids. Only a node
        cache hit refers to a run outside that chain.
        """
        found: dict[str, Artifact] = {}
        source: RunSummary | None = run
        visited: set[str] = set()
        while source is not None and source.run_id not in visited and wanted - found.keys():
            visited.add(source.run_id)
            for art in await self.artifact_store.list_by_run(source.run_id):
                if art.id in wanted:
                    found.setdefault(art.id, art)
            parent_id = source.forked_from or source.resumed_from
            source = await self.execution_store.get_run(parent_id) if parent_id else None
        for art_id in wanted - found.keys():
            cached = await self.artifact_store.get(art_id)
            if cached is not None:
                found[art_id] = cached
        return found

    async def _record_reused(
        self,
        reused: dict[str, tuple[ExecutionRecord, list[Artifact]]],
        topo_order: list[str],
        run_id: str,
        trace_id: str,
    ) -> dict[str, list[Artifact]]:
        """Record the reused steps in the new run; returns their outputs."""
        for step in topo_order:
            if step not in reused:
                continue
            orig_rec, _ = reused[step]
            await self.execution_store.record(ExecutionRecord(
                id=f"rec_{uuid.uuid4().hex[:12]}",
                run_id=run_id,
                task_id=step,
                agent_id=orig_rec.agent_id,
                status=TaskStatus.COMPLETED,
                input_artifact_refs=orig_rec.input_artifact_refs,
                output_artifact_refs=orig_rec.output_artifact_refs,
                latency_ms=0,
                trace_id=trace_id,
                tool_calls=reused_tool_calls(orig_rec.tool_calls, orig_rec.run_id),
                assertions=reused_assertions(orig_rec),
            ))
        return {step: artifacts for step, (_, artifacts) in reused.items()}

    async def snapshot_spec(self, run: RunSummary) -> WorkflowSpec | None:
        """The workflow spec *run* was executed with, or None if unavailable.

        None means "cannot verify" — runs recorded before snapshots existed, or
        a snapshot that no longer parses. Drift checking is skipped rather than
        turned into a hard failure for those.
        """
        if not run.workflow_hash:
            return None
        snapshot = await self.execution_store.get_workflow_snapshot(
            run.workflow_hash,
        )
        if not snapshot or "content" not in snapshot:
            return None
        try:
            return WorkflowSpec(**yaml.safe_load(snapshot["content"]))
        except Exception:
            return None

    async def _check_upstream_drift(
        self,
        original_run: RunSummary,
        spec: WorkflowSpec,
        cached_steps: set[str],
    ) -> None:
        """Raise WorkflowDriftError if any node replay would cache has changed.

        Only *cached* nodes are checked: nodes at or after ``from_step`` are
        re-executed, so changing them is the point of replaying.
        """
        original_spec = await self.snapshot_spec(original_run)
        if original_spec is None:
            return

        drifted = [
            nid for nid in sorted(cached_steps)
            if nid in spec.nodes and nid in original_spec.nodes
            and node_definition_changed(spec.nodes[nid], original_spec.nodes[nid])
        ]
        if drifted:
            raise WorkflowDriftError(drifted, original_run.run_id)

    async def _validate_replay_params(
        self,
        original_run_id: str,
        workflow: dict[str, Any] | WorkflowSpec,
        from_step: str,
        allow_drift: bool = False,
    ) -> tuple[WorkflowSpec, DAG, list[str], set[str], set[str]]:
        """Validate replay parameters and compute step partitions.

        Returns (spec, dag, topo_order, cached_steps, re_execute_steps).
        Raises ValueError if the original run or from_step is not found, and
        WorkflowDriftError if a cached node's definition changed (unless
        *allow_drift*).
        """
        original_run = await self.execution_store.get_run(original_run_id)
        if original_run is None:
            raise ValueError(f"Run '{original_run_id}' not found")

        ensure_replayable(original_run)

        if isinstance(workflow, dict):
            spec = WorkflowSpec(**workflow)
        else:
            spec = workflow
        spec = await self.restore_variables(original_run_id, spec)

        if from_step not in spec.nodes:
            raise ValueError(f"Step '{from_step}' not found in workflow")

        dag = DAG.from_workflow(spec)
        topo_order = dag.topological_order()

        from_index = topo_order.index(from_step)
        cached_steps = set(topo_order[:from_index])
        re_execute_steps = set(topo_order[from_index:])

        if not allow_drift:
            await self._check_upstream_drift(original_run, spec, cached_steps)

        return spec, dag, topo_order, cached_steps, re_execute_steps

    async def replay(
        self,
        original_run_id: str,
        workflow: dict[str, Any] | WorkflowSpec,
        from_step: str,
        agent_swaps: dict[str, str] | None = None,
        allow_drift: bool = False,
        prompt_swaps: dict[str, str] | None = None,
    ) -> RunSummary:
        """Create a new immutable run, caching steps before from_step."""
        prepared = await self.prepare_replay(
            original_run_id, workflow, from_step, agent_swaps=agent_swaps,
            allow_drift=allow_drift, prompt_swaps=prompt_swaps,
        )
        return await self._execute(prepared)

    async def prepare_replay(
        self,
        original_run_id: str,
        workflow: dict[str, Any] | WorkflowSpec,
        from_step: str,
        agent_swaps: dict[str, str] | None = None,
        allow_drift: bool = False,
        prompt_swaps: dict[str, str] | None = None,
        run_id: str | None = None,
    ) -> PreparedRun:
        """Validate the replay and store the new run without executing it.

        ``prompt_swaps`` replaces the system prompt of re-executed nodes.
        """
        spec, dag, topo_order, cached_steps, re_execute_steps = (
            await self._validate_replay_params(
                original_run_id, workflow, from_step, allow_drift=allow_drift,
            )
        )
        original_run = await self.execution_store.get_run(original_run_id)
        assert original_run is not None  # checked by _validate_replay_params
        run_spec = self._with_swaps(
            spec, re_execute_steps, agent_swaps or {}, prompt_swaps or {},
        )
        check_no_missing_vars(
            run_spec, await self.snapshot_spec(original_run), re_execute_steps,
        )
        reused = await self._load_reused(original_run, cached_steps, spec)

        run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        trace_id = f"trace_{uuid.uuid4().hex[:12]}"

        # Snapshot the workflow so this replay is itself drift-checkable later.
        workflow_hash = await self.execution_store.store_workflow_snapshot(
            yaml.dump(spec.model_dump(exclude={"source_path"}), sort_keys=True),
            version=spec.version,
        )

        summary = RunSummary(
            run_id=run_id,
            workflow_name=spec.name,
            workflow_path=spec.source_path,
            workflow_hash=workflow_hash,
            status="running",
            total_nodes=len(spec.nodes),
            forked_from=original_run_id,
            forked_at_step=from_step,
        )
        await self.execution_store.create_run(summary)

        seeded = await self._record_reused(reused, topo_order, run_id, trace_id)
        return PreparedRun(run_id=run_id, spec=run_spec, seeded=seeded)

    def _with_swaps(
        self, spec: WorkflowSpec, re_execute_steps: set[str],
        agent_swaps: dict[str, str], prompt_swaps: dict[str, str],
    ) -> WorkflowSpec:
        """A copy of *spec* with replaced agents and system prompts."""
        for node_id in prompt_swaps:
            if node_id not in spec.nodes:
                raise ValueError(f"Prompt swap: node '{node_id}' not found in workflow")
            if node_id not in re_execute_steps:
                raise ValueError(
                    f"Prompt swap: node '{node_id}' runs before the replayed step, so "
                    "its earlier output is reused. Replay from that node instead."
                )
        spec = spec.model_copy(deep=True)
        for node_id, agent in agent_swaps.items():
            if node_id in spec.nodes:
                spec.nodes[node_id].agent = agent
        for node_id, prompt in prompt_swaps.items():
            spec.nodes[node_id].system_prompt = substitute_text(prompt, self._variables)
        return spec

    async def _execute(self, prepared: PreparedRun) -> RunSummary:
        """Run the nodes that are not seeded, on the normal engine.

        So replay and resume honour everything a run does: when-conditions,
        output_schema / repair / fallbacks, foreach, budgets, assertions,
        workspace, cache.
        """
        return await self._orchestrator().run_workflow(
            prepared.spec, run_id=prepared.run_id, seeded=prepared.seeded,
            prior_cost=prepared.prior_cost,
        )

    def _orchestrator(self) -> Orchestrator:
        from binex.runtime.orchestrator import Orchestrator

        return Orchestrator(
            artifact_store=self.artifact_store,
            execution_store=self.execution_store,
            dispatcher=self.dispatcher,
            interactive=False,
        )
