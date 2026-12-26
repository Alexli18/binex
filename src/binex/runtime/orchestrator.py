"""Orchestrator — load workflow, build DAG, schedule, dispatch, collect results."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import uuid
from collections import Counter
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import click
import yaml

from binex.adapters.base import ChargedAdapterError, adapter_settings
from binex.graph.dag import DAG
from binex.graph.scheduler import Scheduler
from binex.models.artifact import Artifact, Lineage
from binex.models.assertion import Assertion, AssertionResult
from binex.models.cache import CacheEntry
from binex.models.cost import CostRecord
from binex.models.execution import RunSummary
from binex.models.task import RetryPolicy, TaskNode, TaskStatus
from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime._node_executor import (
    collect_input_artifacts,
    now_ms,
    record_execution,
    reused_assertions,
    reused_tool_calls,
    with_unused_ids,
)
from binex.runtime.back_edge import evaluate_back_edge, evaluate_when
from binex.runtime.budget import (
    check_batch_budget,
    get_effective_policy,
    get_node_max_cost,
    skip_all_remaining,
)
from binex.runtime.budget_gate import BudgetGate
from binex.runtime.concurrency import ConcurrencyLimiter
from binex.runtime.dispatcher import Dispatcher
from binex.runtime.pattern_loop import is_last_round, pattern_loop, pattern_result
from binex.runtime.reuse import ReusedState
from binex.settings import Settings
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore
from binex.telemetry import get_tracer
from binex.webhook import WebhookSender

if TYPE_CHECKING:
    from binex.eval.node_assertions import JudgeStatus

logger = logging.getLogger(__name__)

# How long a cancelled run waits for its nodes to unwind (close a request, an
# adapter's cleanup) before it is finalised without them.
CANCEL_GRACE_SECONDS = 5.0


@dataclass
class _NodeOutcome:
    """What running a node's task gave, whether it succeeded or failed."""

    error: str | None = None  # None = succeeded
    artifacts: list[Artifact] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] | None = None


_FAILED_BY_USER = "failed by the user: the maximum of iterations was reached"


def _not_checked_yet(node: NodeSpec, results: list[AssertionResult] | None) -> bool:
    """Does *node* declare an assertion that a cached output never passed (#273)?"""
    passed = [
        (r.name, r.checks, r.rubric) for r in results or [] if r.status == "passed"
    ]
    return any(
        (a.name, a.describe_checks(), a.judge) not in passed for a in node.assertions
    )


def _warn_over_budget(spent: float, limit: float) -> None:
    msg = f"Budget exceeded: ${spent:.2f} / ${limit:.2f} (policy: warn, continuing)"
    logger.warning(msg)
    click.echo(f"\u26a0 {msg}", err=True)


class Orchestrator:
    """Runs a workflow: parse -> DAG -> schedule -> dispatch -> collect."""

    def __init__(
        self,
        artifact_store: ArtifactStore,
        execution_store: ExecutionStore,
        *,
        stream: bool = False,
        stream_callback: Callable[[str], None] | None = None,
        event_callback: Callable[[dict[str, Any]], Any] | None = None,
        interactive: bool = True,
        cache: bool = False,
        offline: bool = False,
        no_cache: bool = False,
        dispatcher: Dispatcher | None = None,
    ) -> None:
        self.artifact_store = artifact_store
        self.execution_store = execution_store
        # Replay/resume hand in the dispatcher their caller registered adapters on.
        if dispatcher is None:
            dispatcher = Dispatcher(event_callback=self._emit_event)
        elif dispatcher.event_callback is None:
            dispatcher.event_callback = self._emit_event
        self.dispatcher = dispatcher
        self._pending_feedback: dict[str, list[Artifact]] = {}
        self._used_artifact_ids: dict[str, set[str]] = {}  # node_id -> ids (#235)
        self._cache_requests: Counter[tuple[str, str]] = Counter()  # (node_id, key) (#247)
        self._active_run = False
        # Dynamic fan-out (#77): per-run foreach bookkeeping.
        self._foreach_groups: dict[str, Any] = {}  # aggregator_id -> ForeachGroup
        self._worker_group: dict[str, Any] = {}     # worker_id -> ForeachGroup
        self._tolerated_failures: set[str] = set()  # continue-worker failures
        # Shared workspace (#75): per-run git-backed dir + writer serialization.
        self._workspace: Any = None
        self._workspace_lock: Any = None
        self._judge_ledger: Any = None  # per-run JudgeLedger (#147)
        # Cancellation (#182): node tasks still running, and what is needed to
        # finalise the run if it is cancelled (None once it is finalised).
        self._in_flight: set[asyncio.Task[None]] = set()
        self._unfinished: tuple[RunSummary, Scheduler, float] | None = None
        self._stream = stream
        self._stream_callback = stream_callback
        self._event_callback = event_callback
        self._interactive = interactive
        # Serializes terminal prompts from concurrently running nodes.
        self._prompt_lock = asyncio.Lock()
        # Node caching: run-level flags. Per-node `cache: true` also opts in.
        self._cache = cache
        self._offline = offline  # only-from-cache; a miss fails the node
        self._no_cache = no_cache  # ignore node cache entirely (#151 eval trials)
        # Default cap; replaced per-run once the workflow spec is known.
        self._limiter = ConcurrencyLimiter(Settings().max_concurrency)

    async def _emit_event(self, event: dict[str, Any]) -> None:
        """Emit a lifecycle event if a callback is configured."""
        if self._event_callback is not None:
            result = self._event_callback(event)
            if asyncio.iscoroutine(result):
                await result

    async def run_workflow(
        self,
        workflow: dict[str, Any] | WorkflowSpec,
        *,
        user_vars: dict[str, str] | None = None,
        run_id: str | None = None,
        reused: ReusedState | None = None,
    ) -> RunSummary:
        """Run *workflow* to completion.

        ``reused`` is the state to start from: replay and resume take over the
        results of an earlier run this way, so every other node goes through
        exactly the same engine as a fresh run.

        Cancelling the task that awaits this stops the run (#182): node tasks are
        cancelled, no new node starts, the run is stored as ``cancelled`` with
        the cost recorded so far, and ``CancelledError`` propagates.
        """
        if isinstance(workflow, dict):
            spec = WorkflowSpec(**workflow)
        else:
            # Dynamic fan-out adds worker/aggregator nodes to the spec during the
            # run; work on a copy so the caller's spec (UI, re-runs) stays intact.
            spec = workflow.model_copy(deep=True)

        # Per-run bookkeeping (foreach groups, workspace, pending feedback) lives
        # on the instance, so one Orchestrator runs one workflow at a time.
        # Fail loudly instead of letting two runs corrupt each other's state.
        if self._active_run:
            raise RuntimeError(
                "Orchestrator is already running a workflow; "
                "create one Orchestrator per concurrent run",
            )
        self._active_run = True
        try:
            tracer = get_tracer()
            with tracer.start_as_current_span("binex.run") as span:
                span.set_attribute("workflow.name", spec.name)
                return await self._run_workflow_inner(
                    spec, span, run_id=run_id,
                    reused=reused or ReusedState(),
                )
        except asyncio.CancelledError:
            await self._finalize_cancelled()
            raise
        finally:
            try:
                await self._stop_in_flight()
                await self._close_connections()
            finally:
                self._unfinished = None
                self._active_run = False

    async def _stop_in_flight(self) -> None:
        """Cancel node tasks that are still running and wait for them to unwind."""
        tasks, self._in_flight = self._in_flight, set()
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        done, stuck = await asyncio.wait(tasks, timeout=CANCEL_GRACE_SECONDS)
        for task in done:
            if not task.cancelled() and (exc := task.exception()) is not None:
                logger.warning("Node task failed while being cancelled: %s", exc)
        if stuck:
            logger.warning("%d node task(s) did not stop after cancellation", len(stuck))

    async def _finalize_cancelled(self) -> None:
        """Stop the nodes, then store the run as cancelled with its real cost."""
        await self._stop_in_flight()
        if self._unfinished is None:  # not started, or already finalised
            return
        summary, scheduler, prior_cost = self._unfinished
        try:
            cost = await self.execution_store.get_run_cost_summary(summary.run_id)
            summary.total_cost = prior_cost + cost.total_cost
            summary.completed_nodes = len(scheduler.completed)
            summary.failed_nodes = len(scheduler.failed)
            summary.skipped_nodes = len(scheduler.skipped)
            summary.completed_at = datetime.now(UTC)
            summary.status = "cancelled"
            await self.execution_store.update_run(summary)
        except Exception:  # the cancellation itself must still propagate
            logger.exception("Could not store run '%s' as cancelled", summary.run_id)

    async def _close_connections(self) -> None:
        """Release MCP servers and adapters, however the run ended."""
        mcp_mgr = getattr(self.dispatcher, "_mcp_manager", None)
        if mcp_mgr is not None:
            await mcp_mgr.close_all()

        # Close CAO adapter HTTP clients if any
        for adapter in self.dispatcher.adapters():
            close_fn = getattr(adapter, "close", None)
            if close_fn is not None and callable(close_fn):
                try:
                    await close_fn()
                except Exception:
                    logger.debug("Failed to close adapter %s", adapter, exc_info=True)

    def _reset_for_run(self, spec: WorkflowSpec, run_id: str, reused: ReusedState) -> None:
        """State that belongs to one run: an orchestrator can execute several."""
        self._foreach_groups = {}
        self._worker_group = {}
        self._tolerated_failures = set()
        self._pending_feedback = {}
        self._used_artifact_ids = {}
        self._cache_requests = Counter()

        # Judge spend (#147): recorded, and checked against the budget per call.
        # Only built when a node has a judge — it pulls in litellm (slow import).
        self._judge_ledger = None
        if any(a.judge for n in spec.nodes.values() for a in n.assertions):
            from binex.eval.judge_ledger import JudgeLedger

            self._judge_ledger = JudgeLedger(
                self.execution_store, run_id, spec.budget,
                prior_cost=reused.prior_cost,
            )

        # Shared workspace (#75): materialize a git-backed dir for this run.
        self._workspace = None
        self._workspace_lock = None
        if spec.workspace is not None:
            from binex.runtime.rwlock import AsyncRWLock
            from binex.runtime.workspace import Workspace, WorkspaceConfig

            cfg = WorkspaceConfig.from_obj(spec.workspace)
            if cfg is not None:
                self._workspace = (
                    Workspace.create(run_id, cfg) if reused.workspace is None
                    else Workspace.restore_from(run_id, reused.workspace)
                )
                self._workspace_lock = AsyncRWLock()

        # Cap concurrent node execution: workflow field > env > default.
        self._limiter = ConcurrencyLimiter.from_spec(
            spec.concurrency, Settings().max_concurrency,
        )

    async def _store_run_start(self, spec: WorkflowSpec, run_id: str) -> RunSummary:
        """Store the workflow snapshot and the record of the running run."""
        workflow_yaml = yaml.dump(
            spec.model_dump(exclude={"source_path"}), sort_keys=True,
        )
        workflow_hash = await self.execution_store.store_workflow_snapshot(
            workflow_yaml, version=spec.version,
        )

        # Check if run was pre-created (e.g. by Web UI for human workflows)
        existing = await self.execution_store.get_run(run_id)
        if existing:
            existing.status = "running"
            existing.total_nodes = len(spec.nodes)
            existing.workflow_hash = workflow_hash
            await self.execution_store.update_run(existing)
            return existing

        from binex.git_info import capture_git_meta

        git_sha, git_dirty = capture_git_meta(spec.source_path)
        summary = RunSummary(
            run_id=run_id,
            workflow_name=spec.name,
            workflow_path=spec.source_path,
            workflow_hash=workflow_hash,
            status="running",
            total_nodes=len(spec.nodes),
            git_sha=git_sha,
            git_dirty=git_dirty,
        )
        await self.execution_store.create_run(summary)
        return summary

    async def _run_workflow_inner(
        self,
        spec: WorkflowSpec,
        span: Any,
        *,
        run_id: str | None = None,
        reused: ReusedState,
    ) -> RunSummary:
        prior_cost = reused.prior_cost
        dag = DAG.from_workflow(spec)
        scheduler = Scheduler(dag)
        run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        trace_id = f"trace_{uuid.uuid4().hex[:12]}"

        self._reset_for_run(spec, run_id, reused)
        summary = await self._store_run_start(spec, run_id)
        self._unfinished = (summary, scheduler, prior_cost)

        # node_id -> list of output artifacts
        node_artifacts: dict[str, list[Artifact]] = {}
        node_artifacts_history: dict[str, list[list[Artifact]]] = {}
        for node_id, artifacts in reused.outputs.items():
            node_artifacts[node_id] = list(artifacts)
            self._used_artifact_ids[node_id] = {a.id for a in artifacts}
            scheduler.mark_completed(node_id)
        for node_id, repeats in reused.rounds.items():
            scheduler.set_execution_count(node_id, repeats)
        # The earlier run stopped between two rounds of a loop: start the next one
        for node_id in reused.open_loops:
            await self._finish_round(
                spec, scheduler, dag, node_id, node_artifacts, node_artifacts_history,
            )
        accumulated_cost = prior_cost
        budget_exceeded = False
        budget_warned = False
        # Nodes ready together must also fit into the budget together (#150)
        gate = (
            BudgetGate(spec, spec.budget.max_cost)
            if spec.budget and spec.budget.policy == "stop" and not self._offline else None
        )

        # Event-driven loop: dispatch every ready node immediately (the
        # concurrency limiter caps how many actually run), then wake on the
        # first completion \u2014 no batch barrier, no polling. A slow node no
        # longer blocks nodes whose dependencies already completed.
        self._in_flight = set()
        while True:
            # Budget gates only the dispatch of *new* work; skip the check when
            # nothing is ready so a floating-point overshoot on the final node
            # doesn't flip a finished run to over_budget.
            if not budget_exceeded and scheduler.ready_nodes():
                budget_action = check_batch_budget(spec, accumulated_cost)
                if budget_action == "stop":
                    budget_exceeded = True
                    skip_all_remaining(scheduler, scheduler.ready_nodes())
                elif budget_action == "warn" and spec.budget and not budget_warned:
                    budget_warned = True
                    _warn_over_budget(accumulated_cost, spec.budget.max_cost)

            # Dispatch the whole ready frontier. Re-check after each batch
            # because when-skips synchronously unblock further nodes.
            if not budget_exceeded:
                while ready := scheduler.ready_nodes():
                    # Dynamic fan-out (#77): expand foreach templates and run
                    # aggregators inline (they mutate dag/scheduler, so must not
                    # race concurrent dispatch). Re-loop so the freshly added
                    # workers / unblocked nodes get dispatched next pass.
                    if await self._process_foreach_ready(
                        spec, dag, scheduler, run_id, trace_id,
                        ready, node_artifacts, accumulated_cost,
                    ):
                        continue
                    if gate is not None:
                        ready = await self._admit_to_budget(
                            gate, spec, dag, scheduler, ready, node_artifacts,
                            accumulated_cost,
                        )
                        if not ready:
                            break  # the rest wait for the running nodes
                    coros = self._schedule_ready_nodes(
                        spec, dag, scheduler, run_id, trace_id,
                        ready, node_artifacts, accumulated_cost,
                        node_artifacts_history,
                    )
                    if not coros:
                        continue  # every ready node was skipped
                    for coro in coros:
                        self._in_flight.add(asyncio.ensure_future(coro))

            if not self._in_flight:
                break

            done, self._in_flight = await asyncio.wait(
                self._in_flight, return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    logger.error("Node execution task crashed: %s", exc)

            # Update accumulated cost from store (nodes + judges)
            cost_summary = await self.execution_store.get_run_cost_summary(run_id)
            accumulated_cost = prior_cost + cost_summary.total_cost

            # A judge call refused under policy "stop" means the budget is spent:
            # stop dispatching, the same as the batch check does (#147).
            if (
                self._judge_ledger is not None and self._judge_ledger.exceeded
                and not budget_exceeded
            ):
                budget_exceeded = True
                skip_all_remaining(scheduler, scheduler.ready_nodes())

        await self._store_run_end(
            summary, scheduler, span, accumulated_cost, budget_exceeded=budget_exceeded,
        )
        # Fire webhook if configured
        webhook_url = (
            spec.webhook.url if spec.webhook
            else os.environ.get("BINEX_WEBHOOK_URL")
        )
        sender = WebhookSender.from_config(url=webhook_url)
        if sender is not None:
            await self._fire_webhook(sender, spec, summary)

        return summary

    async def _store_run_end(
        self, summary: RunSummary, scheduler: Scheduler, span: Any, total_cost: float,
        *, budget_exceeded: bool,
    ) -> None:
        """Complete *summary* with the outcome of the run and store it."""
        # `binex cancel` in another process marks the run without stopping it;
        # finishing must not turn that terminal status into "completed" (#182).
        stored = await self.execution_store.get_run(summary.run_id)
        marked_cancelled = stored is not None and stored.status == "cancelled"

        summary.completed_at = datetime.now(UTC)
        summary.completed_nodes = len(scheduler.completed)
        summary.failed_nodes = len(scheduler.failed)
        summary.skipped_nodes = len(scheduler.skipped)
        summary.total_cost = total_cost
        summary.status = "cancelled" if marked_cancelled else self._determine_final_status(
            budget_exceeded, scheduler, self._tolerated_failures,
        )

        span.set_attribute("run.id", summary.run_id)
        span.set_attribute("run.status", summary.status)
        span.set_attribute("run.total_cost", summary.total_cost)
        span.set_attribute("run.node_count", summary.total_nodes)

        await self.execution_store.update_run(summary)
        self._unfinished = None

    def _workspace_access(self, node_spec: NodeSpec) -> Any:
        """Return the read/write workspace lock for a node, or a no-op context."""
        if self._workspace_lock is None or node_spec.workspace is None:
            return contextlib.nullcontext()
        if node_spec.workspace == "write":
            return self._workspace_lock.write()
        return self._workspace_lock.read()

    # ------------------------------------------------------------------
    # Dynamic fan-out (#77)
    # ------------------------------------------------------------------

    async def _process_foreach_ready(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        ready: list[str],
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float,
    ) -> bool:
        """Expand ready foreach templates and run ready aggregators inline.

        Returns True if anything was handled (so the caller re-loops).
        """
        handled = False
        for node_id in list(ready):
            if node_id in self._foreach_groups:
                await self._run_aggregator(
                    scheduler, run_id, trace_id, node_id, node_artifacts,
                )
                handled = True
            elif (
                node_id in spec.nodes and spec.nodes[node_id].foreach
                and (when := spec.nodes[node_id].when)
                and not evaluate_when(when, node_artifacts)
            ):
                scheduler.mark_skipped(node_id)
                handled = True
            elif node_id in spec.nodes and spec.nodes[node_id].foreach:
                await self._expand_foreach(
                    spec, dag, scheduler, run_id, trace_id,
                    node_id, node_artifacts, accumulated_cost,
                )
                handled = True
        return handled

    async def _expand_foreach(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        foreach_id: str,
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float,
    ) -> None:
        from binex.runtime.foreach import (
            ForeachError,
            ForeachGroup,
            aggregator_node_id,
            build_aggregator_spec,
            build_worker_spec,
            estimate_expansion_cost,
            item_identity,
            make_item_artifact,
            parse_items,
            worker_node_id,
        )

        fnode = spec.nodes[foreach_id]
        mapper_arts = node_artifacts.get(fnode.foreach or "", [])
        try:
            content = mapper_arts[0].content if mapper_arts else None
            items = parse_items(content)
        except (ForeachError, IndexError) as exc:
            await self._fail_foreach(
                scheduler, run_id, trace_id, foreach_id,
                f"foreach mapper '{fnode.foreach}': {exc}",
            )
            return

        if len(items) > fnode.max_items:
            await self._fail_foreach(
                scheduler, run_id, trace_id, foreach_id,
                f"mapper returned {len(items)} items > max_items "
                f"{fnode.max_items} (raise max_items to allow)",
            )
            return

        est = estimate_expansion_cost(fnode, len(items))
        if (
            est is not None and spec.budget is not None
            and accumulated_cost + est > spec.budget.max_cost
        ):
            await self._fail_foreach(
                scheduler, run_id, trace_id, foreach_id,
                f"expanding {len(items)} workers (est. ${est:.2f}) would exceed "
                f"budget ${spec.budget.max_cost:.2f} "
                f"(${accumulated_cost:.2f} already spent)",
            )
            return

        # A review that sent this node back speaks to every worker
        feedback = self._pending_feedback.pop(foreach_id, [])
        agg_id = aggregator_node_id(foreach_id)
        dag.rewire_dependents(foreach_id, agg_id)  # before the workers depend on it
        worker_ids: list[str] = []
        seen: set[str] = set()
        for i, item in enumerate(items):
            ident = item_identity(item, fnode.item_key, i)
            wid = worker_node_id(foreach_id, ident)
            if wid in seen:
                wid = f"{wid}-{i}"  # identity collision → disambiguate
            seen.add(wid)
            worker_ids.append(wid)
            spec.nodes[wid] = build_worker_spec(fnode, wid)
            dag.add_node(wid, {foreach_id})
            scheduler.add_node(wid, 1)
            item_art = make_item_artifact(run_id, wid, item)
            await self.artifact_store.store(item_art)
            self._pending_feedback[wid] = [item_art, *feedback]

        spec.nodes[agg_id] = build_aggregator_spec(fnode, agg_id, worker_ids)
        dag.add_node(agg_id, set(worker_ids))
        scheduler.add_node(agg_id, len(worker_ids))

        group = ForeachGroup(
            foreach_id=foreach_id, mapper_id=fnode.foreach or "",
            aggregator_id=agg_id, worker_ids=worker_ids,
            on_item_failure=fnode.on_item_failure, outputs=list(fnode.outputs),
        )
        self._foreach_groups[agg_id] = group
        for wid in worker_ids:
            self._worker_group[wid] = group

        # The placeholder is done; its dependents now wait on the aggregator.
        scheduler.mark_completed(foreach_id)
        node_artifacts[foreach_id] = []
        await self._emit_event({
            "type": "foreach:expanded", "run_id": run_id, "node_id": foreach_id,
            "workers": len(worker_ids),
            "timestamp": datetime.now(UTC).isoformat(),
        })
        await record_execution(
            self.execution_store, run_id=run_id, node_id=foreach_id,
            agent_id="internal://foreach", status=TaskStatus.COMPLETED,
            input_artifacts=collect_input_artifacts(dag, foreach_id, node_artifacts),
            output_artifacts=[], latency_ms=0,
            trace_id=trace_id, error=None,
        )

    async def _finish_round(
        self,
        spec: WorkflowSpec,
        scheduler: Scheduler,
        dag: DAG,
        node_id: str,
        node_artifacts: dict[str, list[Artifact]],
        node_artifacts_history: dict[str, list[list[Artifact]]],
        *,
        pattern_done: bool = False,
    ) -> None:
        """Start the next round if the back-edge of *node_id* asks for one."""
        reset = await evaluate_back_edge(
            spec, scheduler, dag, node_id, node_artifacts, node_artifacts_history,
            self._pending_feedback, interactive=self._interactive,
            pattern_done=pattern_done,
        )
        # A foreach node in the loop gets new items, so it expands anew (#259)
        for agg_id, group in list(self._foreach_groups.items()):
            if group.foreach_id not in reset:
                continue
            added = {agg_id, *group.worker_ids}
            dag.rewire_dependents(agg_id, group.foreach_id)
            dag.remove_nodes(added)
            scheduler.remove_nodes(added)
            del self._foreach_groups[agg_id]
            self._tolerated_failures -= added
            for nid in added:
                del spec.nodes[nid]
                self._worker_group.pop(nid, None)
                self._pending_feedback.pop(nid, None)
                node_artifacts.pop(nid, None)

    async def _run_aggregator(
        self,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        agg_id: str,
        node_artifacts: dict[str, list[Artifact]],
    ) -> None:
        from binex.runtime.foreach import build_aggregate_content

        group = self._foreach_groups[agg_id]
        content = build_aggregate_content(group, node_artifacts)
        derived = [
            a.id for wid in group.worker_ids for a in node_artifacts.get(wid, [])
        ]
        art = Artifact(
            id=f"art_{uuid.uuid4().hex[:12]}", run_id=run_id, type="result",
            content=content,
            lineage=Lineage(produced_by=agg_id, derived_from=derived),
        )
        await self.artifact_store.store(art)
        node_artifacts[agg_id] = [art]
        scheduler.mark_completed(agg_id)
        await self._emit_event({
            "type": "foreach:aggregated", "run_id": run_id, "node_id": agg_id,
            "succeeded": content["succeeded"], "failed": len(content["failed"]),
            "total": content["total"],
            "timestamp": datetime.now(UTC).isoformat(),
        })
        await record_execution(
            self.execution_store, run_id=run_id, node_id=agg_id,
            agent_id="internal://foreach-aggregator", status=TaskStatus.COMPLETED,
            input_artifacts=[], output_artifacts=[art], latency_ms=0,
            trace_id=trace_id, error=None,
        )

    async def _fail_foreach(
        self,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        foreach_id: str,
        error: str,
    ) -> None:
        """Fail a foreach node (bad mapper output / guardrail tripped)."""
        scheduler.mark_failed(foreach_id)
        await self._emit_event({
            "type": "node:failed", "run_id": run_id, "node_id": foreach_id,
            "error": error, "timestamp": datetime.now(UTC).isoformat(),
        })
        await record_execution(
            self.execution_store, run_id=run_id, node_id=foreach_id,
            agent_id="internal://foreach", status=TaskStatus.FAILED,
            input_artifacts=[], output_artifacts=[], latency_ms=0,
            trace_id=trace_id, error=error,
        )

    async def _admit_to_budget(
        self,
        gate: BudgetGate,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        ready: list[str],
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float,
    ) -> list[str]:
        """The ready nodes that may be scheduled now; the others stay ready."""
        # A node whose condition is not met costs nothing: let it be skipped
        skipped = [
            nid for nid in ready
            if (when := spec.nodes[nid].when) and not evaluate_when(when, node_artifacts)
        ]
        return skipped + await gate.admit(
            [nid for nid in ready if nid not in skipped], scheduler,
            spent=accumulated_cost,
            reserved=self._judge_ledger.reserved if self._judge_ledger is not None else 0.0,
            inputs_of=lambda nid: collect_input_artifacts(
                dag, nid, node_artifacts, self._pending_feedback.get(nid),
            ),
        )

    def _schedule_ready_nodes(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        ready: list[str],
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float,
        node_artifacts_history: dict[str, list[list[Artifact]]] | None = None,
    ) -> list[Coroutine[Any, Any, None]]:
        """Evaluate when-conditions and schedule ready nodes for execution."""
        if node_artifacts_history is None:
            node_artifacts_history = {}
        tasks = []
        for node_id in ready:
            node_spec = spec.nodes[node_id]
            # foreach templates and aggregators are driven by the inline
            # _process_foreach_ready pass, never dispatched as agent tasks.
            if node_id in self._foreach_groups or node_spec.foreach:
                continue
            if node_spec.when:
                if not evaluate_when(node_spec.when, node_artifacts):
                    scheduler.mark_skipped(node_id)
                    continue

            scheduler.mark_running(node_id)
            tasks.append(
                self._guarded_execute_node(
                    spec, dag, scheduler, run_id, trace_id,
                    node_id, node_artifacts, accumulated_cost,
                    node_artifacts_history,
                )
            )
        return tasks

    async def _guarded_execute_node(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        node_id: str,
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float,
        node_artifacts_history: dict[str, list[list[Artifact]]],
    ) -> None:
        """Run a node; if its coroutine crashes, fail the node *visibly*.

        `_execute_node` records failures it anticipates (adapter errors,
        assertions). Anything it does not — a store error, a bug — used to be
        only logged by the run loop: the node stayed "running", no
        ``node:failed`` event fired and the cause never reached the history.
        """
        try:
            await self._execute_node(
                spec, dag, scheduler, run_id, trace_id,
                node_id, node_artifacts, accumulated_cost,
                node_artifacts_history,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Node '%s' crashed", node_id)
            if node_id not in scheduler.running:
                return  # already resolved before the crash; nothing to fix up
            scheduler.mark_failed(node_id)
            error_msg = f"internal error: {type(exc).__name__}: {exc}"
            await self._emit_event({
                "type": "node:failed",
                "run_id": run_id,
                "node_id": node_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "error": error_msg,
            })
            try:
                await record_execution(
                    self.execution_store,
                    run_id=run_id, node_id=node_id,
                    agent_id=spec.nodes[node_id].agent,
                    status=TaskStatus.FAILED,
                    input_artifacts=[], output_artifacts=[],
                    latency_ms=0, trace_id=trace_id, error=error_msg,
                )
            except Exception:  # the store itself may be what failed
                logger.exception("Could not record crash of node '%s'", node_id)

    @staticmethod
    def _determine_final_status(
        budget_exceeded: bool, scheduler: Scheduler,
        tolerated_failures: set[str] | None = None,
    ) -> str:
        """Determine the final run status.

        Foreach-worker failures under ``on_item_failure: continue`` are tolerated
        — they are reported in the aggregate, not treated as a run failure (#77).
        """
        if budget_exceeded:
            return "over_budget"
        real_failures = scheduler.failed - (tolerated_failures or set())
        if real_failures:
            return "failed"
        if scheduler.is_complete():
            return "completed"
        return "failed"

    @staticmethod
    async def _fire_webhook(
        sender: WebhookSender,
        spec: WorkflowSpec,
        summary: RunSummary,
    ) -> None:
        """Send webhook notification for run lifecycle event."""
        event_map = {
            "completed": "run.completed",
            "failed": "run.failed",
            "over_budget": "run.budget_exceeded",
        }
        event = event_map.get(summary.status)
        if event is None:
            return

        data: dict[str, Any] = {
            "status": summary.status,
            "total_cost": summary.total_cost,
            "total_nodes": summary.total_nodes,
            "completed_nodes": summary.completed_nodes,
            "failed_nodes": summary.failed_nodes,
            "skipped_nodes": summary.skipped_nodes,
        }
        if summary.status == "over_budget" and spec.budget:
            data["max_cost"] = spec.budget.max_cost

        payload = {
            "event": event,
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": summary.run_id,
            "workflow_name": spec.name,
            "data": data,
        }

        try:
            await sender.send(payload)
        except Exception as exc:
            logger.warning("Webhook delivery error: %s", exc)

    async def _budget_pre_check(
        self,
        spec: WorkflowSpec,
        run_id: str,
        node_id: str,
        node_max: float,
    ) -> str | None:
        """Check node budget before a retry attempt.

        Returns an error message if the retry should be skipped, None otherwise.
        """
        node_cost = await self.execution_store.get_node_cost(run_id, node_id)
        remaining = node_max - node_cost

        if remaining > 0:
            return None

        policy = get_effective_policy(spec)
        if policy == "stop":
            msg = (
                f"Node '{node_id}': budget exhausted "
                f"(${node_cost:.2f}/${node_max:.2f}), skipping retry"
            )
            logger.warning(msg)
            click.echo(f"\u26a0 {msg}", err=True)
            return msg

        # warn — interactive prompt or safe default
        if self._interactive:
            proceed = await self._confirm(
                f"\u26a0 Node '{node_id}' retry will likely exceed budget "
                f"(${remaining:.2f} remaining of ${node_max:.2f}). "
                f"Continue?",
            )
        else:
            proceed = False
            logger.info(
                "Node '%s': non-interactive mode, declining over-budget retry",
                node_id,
            )
        if not proceed:
            return f"Node '{node_id}': retry cancelled by user (budget)"
        return None

    async def _confirm(self, message: str) -> bool:
        """Ask the user a yes/no question without blocking the event loop.

        ``click.confirm`` blocks on stdin; called directly from a coroutine it
        froze every in-flight node until the human answered. It now runs in a
        worker thread, one prompt at a time so concurrent nodes do not
        interleave questions on the terminal.
        """
        async with self._prompt_lock:
            return await asyncio.to_thread(click.confirm, message, default=False)

    async def _budget_post_check(
        self,
        spec: WorkflowSpec,
        run_id: str,
        node_id: str,
        node_max: float,
    ) -> bool:
        """Check node budget after execution. Returns True if budget exceeded with stop policy."""
        node_cost = await self.execution_store.get_node_cost(run_id, node_id)

        if node_cost <= node_max:
            return False

        policy = get_effective_policy(spec)
        if policy == "stop":
            msg = (
                f"Node '{node_id}': exceeded budget "
                f"${node_cost:.2f} / ${node_max:.2f}"
            )
            logger.warning(msg)
            click.echo(f"\u26a0 {msg}", err=True)
            return True

        # warn policy — keep result
        msg = (
            f"Node '{node_id}': exceeded budget "
            f"${node_cost:.2f} / ${node_max:.2f} "
            f"(policy: warn, keeping result)"
        )
        logger.warning(msg)
        click.echo(f"\u26a0 {msg}", err=True)
        return False

    async def _execute_node(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        node_id: str,
        node_artifacts: dict[str, list[Artifact]],
        accumulated_cost: float = 0.0,
        node_artifacts_history: dict[str, list[list[Artifact]]] | None = None,
    ) -> None:
        if node_artifacts_history is None:
            node_artifacts_history = {}
        node_spec = spec.nodes[node_id]
        retry_policy = node_spec.retry_policy or (
            spec.defaults.retry_policy if spec.defaults else None
        )
        node_max = get_node_max_cost(
            node_spec, spec, accumulated_cost,
            await self.execution_store.get_node_cost(run_id, node_id),
        )

        task = self._build_task_node(
            spec, run_id, node_id, node_spec, retry_policy,
        )

        input_artifacts = collect_input_artifacts(
            dag, node_id, node_artifacts,
            self._pending_feedback.pop(node_id, []),
        )

        start_ms = now_ms()
        await self._emit_event({
            "type": "node:started",
            "run_id": run_id,
            "node_id": node_id,
            "timestamp": datetime.now(UTC).isoformat(),
        })

        # Node cache: reuse a prior result when nothing that affects this node's
        # output has changed. Opt-in via run-level --cache or per-node cache:true.
        # no_cache: repeated eval trials must each run for real (#151).
        cacheable = not self._no_cache and (self._cache or node_spec.cache)
        cache_key: str | None = None
        if cacheable:
            from binex.runtime.cache_key import compute_cache_key

            request = (node_id, compute_cache_key(task, input_artifacts))
            self._cache_requests[request] += 1
            cache_key = compute_cache_key(
                task, input_artifacts, occurrence=self._cache_requests[request],
            )
            # `--cache` is about paid work. An approval given to an earlier run is
            # not one for this run, unless the node or --offline asks for it (#276).
            ask_again = (
                node_spec.agent.startswith("human://")
                and not node_spec.cache and not self._offline
            )
            hit = None if ask_again else await self._load_cache(cache_key)
            if hit is not None:
                await self._apply_cache_hit(
                    spec, dag, scheduler, run_id, trace_id, node_id, node_spec,
                    input_artifacts, node_artifacts, node_artifacts_history,
                    hit, start_ms,
                )
                return
            if self._offline:
                await self._fail_cache_offline(
                    scheduler, run_id, trace_id, node_id, node_spec,
                    input_artifacts, start_ms,
                )
                return

        # Workspace serialization (#75): writers are mutually exclusive, readers
        # share. Snapshot the workspace after a successful write, inside the lock.
        async with self._workspace_access(node_spec):
            async with self._limiter.slot(node_spec.agent):
                outcome = await self._run_node_task(
                    spec, run_id, node_id, task, input_artifacts, trace_id,
                    node_max, node_artifacts,
                )
            error_msg, output_artifacts = outcome.error, outcome.artifacts
            succeeded = error_msg is None
            if (
                succeeded and self._workspace is not None
                and node_spec.workspace == "write"
            ):
                self._workspace.snapshot(node_id)

        # Post-execution assertions (issue #60): a declared contract that blocks
        # the node — and its dependents — when the output/metrics violate it.
        # Assertions of a repeating pattern are about its result, so they wait
        # for the last round (#204).
        reply = output_artifacts
        last_round = succeeded and is_last_round(
            node_spec, scheduler.get_execution_count(node_id), reply,
        )
        if last_round:
            output_artifacts = await self._take_pattern_result(
                node_id, node_spec, reply, node_artifacts,
            )
        assertions: list[AssertionResult] | None = (
            [] if node_spec.assertions and (last_round or not succeeded) else None
        )
        if last_round and node_spec.assertions:
            assert_error, assertions = await self._check_node_assertions(
                run_id, node_id, node_spec, output_artifacts, start_ms,
            )
            if assert_error is not None:
                succeeded = False
                error_msg = assert_error

        if succeeded and cache_key is not None:
            await self._store_cache(cache_key, run_id, node_id, reply)

        if succeeded:
            scheduler.mark_completed(node_id)
            status = TaskStatus.COMPLETED
            # Evaluate back-edge after successful completion
            await self._finish_round(
                spec, scheduler, dag, node_id, node_artifacts, node_artifacts_history,
                pattern_done=last_round and pattern_loop(node_spec) is not None,
            )
            if node_id in scheduler.failed:  # the user's answer at the limit
                succeeded = False
                status = TaskStatus.FAILED
                error_msg = _FAILED_BY_USER
        else:
            self._mark_failed(scheduler, node_id)
            status = TaskStatus.FAILED

        latency_ms = now_ms() - start_ms
        # Surface model fallback (issue #66) from the produced artifact's metadata.
        meta = output_artifacts[0].metadata if output_artifacts else None
        requested_model = meta.get("requested_model") if meta else None
        actual_model = meta.get("actual_model") if meta else None
        event: dict[str, Any] = {
            "type": f"node:{'completed' if succeeded else 'failed'}",
            "run_id": run_id,
            "node_id": node_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "latency_ms": latency_ms,
            **({"error": error_msg} if error_msg else {}),
        }
        if meta and meta.get("fallbacks"):
            event["fallbacks"] = meta["fallbacks"]
        await self._emit_event(event)
        await record_execution(
            self.execution_store,
            run_id=run_id,
            node_id=node_id,
            agent_id=node_spec.agent,
            status=status,
            input_artifacts=input_artifacts,
            output_artifacts=output_artifacts,
            latency_ms=latency_ms,
            trace_id=trace_id,
            error=error_msg,
            requested_model=requested_model,
            actual_model=actual_model,
            tool_calls=outcome.tool_calls,
            assertions=assertions,
        )

    async def _take_pattern_result(
        self,
        node_id: str,
        node_spec: NodeSpec,
        reply: list[Artifact],
        node_artifacts: dict[str, list[Artifact]],
    ) -> list[Artifact]:
        """The pattern's result if this node only reviews it, else *reply*."""
        result = pattern_result(node_spec, node_id, reply, node_artifacts)
        if result is None:
            return reply
        for art in result:
            await self.artifact_store.store(art)
        node_artifacts[node_id] = result
        return result

    async def _check_node_assertions(
        self,
        run_id: str,
        node_id: str,
        node_spec: NodeSpec,
        output_artifacts: list[Artifact],
        start_ms: int,
    ) -> tuple[str | None, list[AssertionResult]]:
        """Evaluate a node's declared assertions. Returns an error message if any
        do not pass (so the caller can fail the node), or None when all pass,
        and the result of every assertion for the execution record.
        The message starts with ``assertion failed:`` when an assertion was
        violated, ``assertion error:`` when a judge could not answer, or
        ``assertion unknown:`` when a judge lacked the evidence to decide.
        """
        from binex.eval.judge import make_judge, resolve_judge_model
        from binex.eval.judge_ledger import judge_task_id
        from binex.eval.node_assertions import evaluate_assertions, summarize_failures

        content = output_artifacts[0].content if output_artifacts else ""
        latency_ms = now_ms() - start_ms
        node_cost = await self.execution_store.get_node_cost(run_id, node_id)
        judge_id = judge_task_id(node_id)
        judge = (
            make_judge(ledger=self._judge_ledger, task_id=judge_id)
            if any(a.judge for a in node_spec.assertions) else None
        )
        judge_costs: dict[int, float | None] = {}

        async def tracked_judge(a: Assertion, text: str) -> tuple[JudgeStatus, str]:
            """The judge, noting what each call cost (a node may have several)."""
            assert judge is not None
            before = {c.id for c in await self.execution_store.list_costs(run_id)}
            verdict = await judge(a, text)
            spent = [
                c for c in await self.execution_store.list_costs(run_id)
                if c.task_id == judge_id and c.id not in before
            ]
            if spent and all(c.provenance != "unpriced" for c in spent):
                judge_costs[id(a)] = sum(c.cost for c in spent)
            return verdict

        outcomes = await evaluate_assertions(
            node_spec.assertions,
            content=content,
            cost=node_cost,
            latency_ms=latency_ms,
            judge=tracked_judge if judge is not None else None,
        )
        results = [
            AssertionResult(
                name=o.assertion.name,
                checks=o.assertion.describe_checks(),
                status=o.status,
                detail=o.judge_reason if o.passed else o.detail,
                rubric=o.assertion.judge,
                judge_model=(
                    resolve_judge_model(o.assertion.judge_model) if o.assertion.judge else None
                ),
                judge_asked=o.judge_asked if o.assertion.judge else None,
                judge_cost=judge_costs.get(id(o.assertion)),
            )
            for o in outcomes
        ]
        if all(o.passed for o in outcomes):
            return None, results
        # Precedence: a rejection > an error (#145; the verdict is unreliable) >
        # "could not decide" (#154). Each outcome keeps its own tag in the text.
        statuses = {o.status for o in outcomes}
        kind = next(k for k in ("failed", "error", "unknown") if k in statuses)
        return f"assertion {kind}: " + summarize_failures(outcomes), results

    # ------------------------------------------------------------------
    # Node cache
    # ------------------------------------------------------------------

    async def _load_cache(
        self, cache_key: str,
    ) -> tuple[CacheEntry, list[Artifact]] | None:
        """Return (entry, artifacts) on a cache hit, or None (miss/dangling)."""
        entry = await self.execution_store.get_cache_entry(cache_key)
        if entry is None:
            return None
        # From that run only: some adapters give every run the same ids (#230)
        stored = {
            a.id: a for a in await self.artifact_store.list_by_run(entry.run_id)
        }
        if any(art_id not in stored for art_id in entry.artifact_ids):
            return None  # artifact was pruned — treat as a miss
        return entry, [stored[art_id] for art_id in entry.artifact_ids]

    async def _store_cache(
        self, cache_key: str, run_id: str, node_id: str,
        output_artifacts: list[Artifact],
    ) -> None:
        """Record this node's result for reuse by future runs."""
        saved_cost = await self.execution_store.get_node_cost(run_id, node_id)
        await self.execution_store.put_cache_entry(CacheEntry(
            cache_key=cache_key, run_id=run_id, node_id=node_id,
            artifact_ids=[a.id for a in output_artifacts], saved_cost=saved_cost,
        ))

    async def _apply_cache_hit(
        self,
        spec: WorkflowSpec,
        dag: DAG,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        node_id: str,
        node_spec: NodeSpec,
        input_artifacts: list[Artifact],
        node_artifacts: dict[str, list[Artifact]],
        node_artifacts_history: dict[str, list[list[Artifact]]],
        hit: tuple[CacheEntry, list[Artifact]],
        start_ms: int,
    ) -> None:
        """Reuse a cached result: no execution, $0 cost, distinct trace event."""
        entry, artifacts = hit
        node_artifacts[node_id] = artifacts
        self._used_artifact_ids.setdefault(node_id, set()).update(a.id for a in artifacts)
        last_round = is_last_round(
            node_spec, scheduler.get_execution_count(node_id), artifacts,
        )
        if last_round:
            artifacts = await self._take_pattern_result(
                node_id, node_spec, artifacts, node_artifacts,
            )
        assertions = await self._cached_assertions(entry)
        error: str | None = None
        if last_round and _not_checked_yet(node_spec, assertions):
            error, assertions = await self._check_node_assertions(
                run_id, node_id, node_spec, artifacts, start_ms,
            )

        await self.execution_store.record_cost(CostRecord(
            id=f"cost_{uuid.uuid4().hex[:12]}",
            run_id=run_id, task_id=node_id, cost=0.0, source="cache",
        ))
        if error is None:
            scheduler.mark_completed(node_id)
            await self._finish_round(
                spec, scheduler, dag, node_id, node_artifacts, node_artifacts_history,
                pattern_done=last_round and pattern_loop(node_spec) is not None,
            )
            if node_id in scheduler.failed:
                error = _FAILED_BY_USER
        else:
            self._mark_failed(scheduler, node_id)

        latency_ms = now_ms() - start_ms
        await self._emit_event({
            "type": "node:cache_hit",
            "run_id": run_id,
            "node_id": node_id,
            "source_run_id": entry.run_id,
            "saved_cost": entry.saved_cost,
            "timestamp": datetime.now(UTC).isoformat(),
            "latency_ms": latency_ms,
        })
        if error is not None:
            await self._emit_event({
                "type": "node:failed", "run_id": run_id, "node_id": node_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "latency_ms": latency_ms, "error": error,
            })
        await record_execution(
            self.execution_store,
            run_id=run_id, node_id=node_id, agent_id=node_spec.agent,
            status=TaskStatus.COMPLETED if error is None else TaskStatus.FAILED,
            input_artifacts=input_artifacts, output_artifacts=artifacts,
            latency_ms=latency_ms, trace_id=trace_id, error=error,
            # From the artifact, not the source run's record: a node that ran
            # several rounds has several records there.
            tool_calls=reused_tool_calls(
                (artifacts[0].metadata or {}).get("tool_calls") if artifacts else None,
                entry.run_id,
            ),
            assertions=assertions,
            output_run_id=entry.run_id,
        )

    def _mark_failed(self, scheduler: Scheduler, node_id: str) -> None:
        scheduler.mark_failed(node_id)
        # Dynamic fan-out (#77): a failed worker under on_item_failure=continue
        # must not block its aggregator — record the failure and let it proceed.
        group = self._worker_group.get(node_id)
        if group is not None and group.on_item_failure == "continue":
            group.failed.append(node_id)
            self._tolerated_failures.add(node_id)
            scheduler.satisfy_dependents(node_id)

    async def _cached_assertions(self, entry: CacheEntry) -> list[AssertionResult] | None:
        """Assertion results of the execution that produced a cached output."""
        source = [
            r for r in await self.execution_store.list_records(entry.run_id)
            if r.task_id == entry.node_id and r.status == TaskStatus.COMPLETED
        ]
        # A looping node has several records (#247). The last step of a pattern
        # records the pattern's result, not its own reply: then take the last one.
        own = [r for r in source if r.output_artifact_refs == entry.artifact_ids]
        return reused_assertions((own or source)[-1]) if source else None

    async def _fail_cache_offline(
        self,
        scheduler: Scheduler,
        run_id: str,
        trace_id: str,
        node_id: str,
        node_spec: NodeSpec,
        input_artifacts: list[Artifact],
        start_ms: int,
    ) -> None:
        """Offline mode: a cache miss fails the node instead of executing it."""
        scheduler.mark_failed(node_id)
        error_msg = "cache miss in offline mode (--offline)"
        latency_ms = now_ms() - start_ms
        await self._emit_event({
            "type": "node:failed",
            "run_id": run_id, "node_id": node_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "latency_ms": latency_ms, "error": error_msg,
        })
        await record_execution(
            self.execution_store,
            run_id=run_id, node_id=node_id, agent_id=node_spec.agent,
            status=TaskStatus.FAILED,
            input_artifacts=input_artifacts, output_artifacts=[],
            latency_ms=latency_ms, trace_id=trace_id, error=error_msg,
            assertions=[] if node_spec.assertions else None,
        )

    def _build_task_node(
        self,
        spec: WorkflowSpec,
        run_id: str,
        node_id: str,
        node_spec: NodeSpec,
        retry_policy: RetryPolicy | None,
    ) -> TaskNode:
        """Build the TaskNode for a node; the dispatcher owns its retry policy."""
        # Build config dict, injecting output_schema / repair if present
        config = dict(node_spec.config)
        if node_spec.output_schema is not None:
            config["output_schema"] = node_spec.output_schema
        if node_spec.repair is not None:
            config["repair"] = node_spec.repair.model_dump()
        if node_spec.fallbacks:
            config["fallbacks"] = node_spec.fallbacks
        if node_spec.heartbeat_timeout_ms is not None:
            config["heartbeat_timeout_ms"] = node_spec.heartbeat_timeout_ms
        if self._workspace is not None and node_spec.workspace is not None:
            config["_workspace_root"] = str(self._workspace.root)

        deadline_ms, deadline_source = node_spec.deadline_ms, "the node's deadline_ms"
        if not deadline_ms and spec.defaults:
            deadline_ms = spec.defaults.deadline_ms
            deadline_source = (
                "defaults.deadline_ms" if "deadline_ms" in spec.defaults.model_fields_set
                else "the built-in limit of a 'defaults' block without deadline_ms"
            )

        task = TaskNode(
            id=f"{run_id}_{node_id}",
            run_id=run_id,
            node_id=node_id,
            agent=node_spec.agent,
            system_prompt=node_spec.system_prompt,
            tools=node_spec.tools,
            inputs=node_spec.inputs,
            retry_policy=retry_policy,
            deadline_ms=deadline_ms,
            deadline_source=deadline_source,
            config=config,
            adapter_settings=adapter_settings(node_spec.agent, node_spec),
        )
        return task

    async def _run_node_task(
        self,
        spec: WorkflowSpec,
        run_id: str,
        node_id: str,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        node_max: float | None,
        node_artifacts: dict[str, list[Artifact]],
    ) -> _NodeOutcome:
        """Dispatch a node (retries live in the dispatcher) and store its output.

        Every attempt's cost is recorded as it happens — including attempts the
        dispatcher discards for an invalid schema. A node budget vetoes retries
        through the dispatcher's ``before_retry`` hook.
        """
        recorded: set[str] = set()
        calls: list[dict[str, Any]] = []  # of every attempt (#224)

        async def record(cost: CostRecord) -> None:
            if node_max is not None:
                cost.node_budget = node_max
            recorded.add(cost.id)
            await self.execution_store.record_cost(cost)

        async def budget_gate(_attempt: int) -> str | None:
            assert node_max is not None  # only installed for budgeted nodes
            return await self._budget_pre_check(spec, run_id, node_id, node_max)

        try:
            result = await self.dispatcher.dispatch(
                task, input_artifacts, trace_id,
                stream=self._stream,
                stream_callback=self._stream_callback,
                before_retry=budget_gate if node_max is not None else None,
                on_cost=record,
                tool_calls=calls,
            )
        except ChargedAdapterError as exc:
            return _NodeOutcome(error=str(exc), tool_calls=calls or exc.tool_calls)  # #223
        except Exception as exc:  # incl. RetryAbortedError (budget veto)
            return _NodeOutcome(error=str(exc), tool_calls=calls or None)

        # A dispatcher that doesn't report through on_cost (a replacement or
        # plugin) still gets its final cost recorded.
        if result.cost is not None and result.cost.id not in recorded:
            await record(result.cost)

        if node_max is not None and result.cost:
            if await self._budget_post_check(spec, run_id, node_id, node_max):
                return _NodeOutcome(
                    error=f"Node '{node_id}': exceeded budget (stop policy)",
                    tool_calls=calls or None,
                )

        if calls and result.artifacts:
            # A cache hit takes the calls from here, so discarded attempts too
            first = result.artifacts[0]
            first.metadata = {**(first.metadata or {}), "tool_calls": calls}
        used = self._used_artifact_ids.setdefault(node_id, set())
        result.artifacts = with_unused_ids(result.artifacts, used, input_artifacts)
        used.update(a.id for a in result.artifacts)
        for art in result.artifacts:
            await self.artifact_store.store(art)
        node_artifacts[node_id] = result.artifacts
        meta = result.artifacts[0].metadata if result.artifacts else None
        return _NodeOutcome(
            artifacts=result.artifacts,
            tool_calls=calls or (meta or {}).get("tool_calls"),  # #155
        )
