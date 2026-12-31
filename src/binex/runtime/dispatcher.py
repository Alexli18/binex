"""Task dispatcher — resolves adapters, handles retries and deadlines."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from binex.adapters.base import AgentAdapter, ChargedAdapterError
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, ExecutionResult
from binex.models.task import TaskNode
from binex.runtime.progress import HeartbeatTimeoutError, ProgressReporter, run_with_heartbeat
from binex.telemetry import get_tracer


class SchemaValidationError(Exception):
    """Raised when node output fails schema validation."""


class RetryAbortedError(Exception):
    """A ``before_retry`` hook vetoed the next attempt (e.g. node budget)."""


# Hook types: before_retry(attempt) -> veto message or None; on_cost(record).
BeforeRetry = Callable[[int], Awaitable[str | None]]
OnCost = Callable[[CostRecord], Awaitable[None]]


class Dispatcher:
    """Dispatches tasks to the appropriate agent adapter with retry and timeout."""

    def __init__(
        self,
        event_callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._adapters: dict[str, AgentAdapter] = {}
        self._configured: dict[str, list[tuple[dict[str, Any], AgentAdapter]]] = {}
        self.event_callback = event_callback

    def register_adapter(
        self, agent_key: str, adapter: AgentAdapter, settings: dict[str, Any] | None = None,
    ) -> None:
        """Use *adapter* for *agent_key*; with *settings*, only for the nodes that
        have exactly these (:func:`~binex.adapters.base.adapter_settings`)."""
        if settings is None:
            self._configured.pop(agent_key, None)
            self._adapters[agent_key] = adapter
            return
        self._configured.setdefault(agent_key, []).append((settings, adapter))
        self._adapters.setdefault(agent_key, adapter)

    def has_adapter(self, agent_key: str, settings: dict[str, Any] | None = None) -> bool:
        """Whether a node with *settings* has its adapter already."""
        if agent_key not in self._adapters:
            return False
        configured = self._configured.get(agent_key)
        return settings is None or configured is None or any(s == settings for s, _ in configured)

    def adapters(self) -> list[AgentAdapter]:
        """Every registered adapter, once."""
        configured = [a for entries in self._configured.values() for _, a in entries]
        return list({id(a): a for a in [*self._adapters.values(), *configured]}.values())

    def get_adapter(
        self, agent_key: str, settings: dict[str, Any] | None = None,
    ) -> AgentAdapter:
        for own, adapter in self._configured.get(agent_key, ()):
            if own == settings:
                return adapter
        if agent_key not in self._adapters:
            raise KeyError(f"No adapter registered for '{agent_key}'")
        return self._adapters[agent_key]

    async def _call_adapter(
        self,
        adapter: AgentAdapter,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        stream: bool,
        stream_callback: Callable[[str], None] | None,
        progress: ProgressReporter | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        cost_log: list[CostRecord] | None = None,
    ) -> ExecutionResult | list[Artifact]:
        """Call adapter.execute, forwarding the extras to adapters that declare
        the capability (see :class:`~binex.adapters.base.AgentAdapter`)."""
        # The protocol's execute() takes no extras; capable adapters accept them.
        # `is True`, not truthiness: a mock or proxy answers any getattr().
        execute: Any = adapter.execute
        extras: dict[str, Any] = {}
        if stream and getattr(adapter, "supports_streaming", False) is True:
            extras.update(stream=stream, stream_callback=stream_callback)
        elif progress is not None and getattr(adapter, "supports_progress", False) is True:
            extras["progress"] = progress
        if tool_calls is not None and getattr(adapter, "supports_tool_call_log", False) is True:
            extras["tool_calls"] = tool_calls
        if cost_log is not None and getattr(adapter, "supports_cost_log", False) is True:
            extras["cost_log"] = cost_log
        result: ExecutionResult | list[Artifact] = await execute(
            task, input_artifacts, trace_id, **extras,
        )
        return result

    async def dispatch(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        *,
        stream: bool = False,
        stream_callback: Callable[[str], None] | None = None,
        before_retry: BeforeRetry | None = None,
        on_cost: OnCost | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> ExecutionResult:
        """Run a task with the node's retry policy — the single retry loop.

        ``before_retry`` runs before every attempt after the first and may veto
        it (raises :class:`RetryAbortedError`). ``on_cost`` receives the cost of
        *every* attempt as it happens, including attempts discarded for an
        invalid schema; without it those costs are folded into the returned
        result so they are never silently dropped.

        ``tool_calls`` is filled with the tool calls of every attempt, also when
        this raises (#224). A call of an attempt that was followed by another one
        has ``discarded_attempt``, the number of its attempt.
        """
        tracer = get_tracer()
        with tracer.start_as_current_span(f"binex.node.{task.node_id}") as span:
            span.set_attribute("node.id", task.node_id)
            span.set_attribute("node.agent", task.agent)
            try:
                result = await self._dispatch_inner(
                    task, input_artifacts, trace_id,
                    stream=stream, stream_callback=stream_callback,
                    before_retry=before_retry, on_cost=on_cost,
                    tool_calls=[] if tool_calls is None else tool_calls,
                )
                span.set_attribute("node.status", "completed")
                return result
            except Exception as exc:
                span.set_attribute("node.status", "failed")
                span.record_exception(exc)
                raise

    async def _dispatch_inner(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        *,
        stream: bool = False,
        stream_callback: Callable[[str], None] | None = None,
        before_retry: BeforeRetry | None = None,
        on_cost: OnCost | None = None,
        tool_calls: list[dict[str, Any]],
    ) -> ExecutionResult:
        adapter = self.get_adapter(task.agent, task.adapter_settings)
        # 0 retries is still one attempt (#191)
        max_retries = max(1, task.retry_policy.max_retries) if task.retry_policy else 1
        backoff = task.retry_policy.backoff if task.retry_policy else "exponential"
        last_error: Exception | None = None
        output_schema = task.config.get("output_schema")
        collected: list[CostRecord] = []  # of every attempt, when there is no on_cost

        async def report(cost: CostRecord | None) -> None:
            if cost is None:
                return
            if on_cost is not None:
                await on_cost(cost)
            else:
                collected.append(cost)

        for attempt in range(1, max_retries + 1):
            if attempt > 1:
                await asyncio.sleep(_backoff_delay(attempt - 1, backoff))
                if before_retry is not None:
                    veto = await before_retry(attempt)
                    if veto:
                        raise RetryAbortedError(veto)
                for call in tool_calls:
                    call.setdefault("discarded_attempt", attempt - 1)
            made: list[dict[str, Any]] = []
            lost: list[CostRecord] = []  # spent before a deadline, an error, a cancellation
            try:
                # An adapter may keep the previous task for tracing.
                current = task.model_copy(update={"attempt": task.attempt + attempt - 1})
                result = await self._execute_with_timeout(
                    adapter, current, input_artifacts, trace_id,
                    stream, stream_callback, made, lost,
                )
                made = made or _reported_tool_calls(result)
            except (TimeoutError, SchemaValidationError):
                raise
            except ChargedAdapterError as exc:
                # Failed, but billed (#157): record the spend, then retry.
                last_error = exc
                made = made or exc.tool_calls or []
                await report(exc.cost)
                continue
            except Exception as exc:
                last_error = exc
                continue
            finally:
                tool_calls.extend(dict(call) for call in made)
                for cost in lost:
                    await report(cost)

            await report(result.cost)

            if output_schema and result.artifacts:
                # Raises SchemaValidationError once attempts are exhausted.
                feedback = _validate_schema(
                    result, output_schema, task, attempt, max_retries,
                )
                if feedback is not None:
                    input_artifacts = list(input_artifacts) + [feedback]
                    continue

            if collected and result.cost is not None:
                # The last one is this result's own
                result.cost.cost += sum(c.cost for c in collected[:-1])
            return result

        raise last_error  # type: ignore[misc]

    def _make_progress_reporter(self, task: TaskNode) -> ProgressReporter:
        """A reporter that forwards node progress to the runtime event stream."""
        def _on_progress(fraction: float, message: str) -> None:
            if self.event_callback is None:
                return
            result = self.event_callback({
                "type": "node:progress",
                "run_id": task.run_id,
                "node_id": task.node_id,
                "fraction": fraction,
                "message": message,
            })
            if asyncio.iscoroutine(result):
                asyncio.ensure_future(result)

        return ProgressReporter(on_progress=_on_progress)

    async def _execute_with_timeout(
        self,
        adapter: AgentAdapter,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        stream: bool,
        stream_callback: Callable[[str], None] | None,
        tool_calls: list[dict[str, Any]] | None = None,
        cost_log: list[CostRecord] | None = None,
    ) -> ExecutionResult:
        """Execute adapter call with a deadline and/or heartbeat, normalizing type."""
        reporter = self._make_progress_reporter(task)
        coro = self._call_adapter(
            adapter, task, input_artifacts, trace_id,
            stream, stream_callback, reporter, tool_calls, cost_log,
        )

        # A TimeoutError of the adapter's own (a slow HTTP call, say) is not our
        # deadline and must keep its text.
        adapter_errors: list[TimeoutError] = []

        async def call() -> ExecutionResult | list[Artifact]:
            try:
                return await coro
            except TimeoutError as exc:
                adapter_errors.append(exc)
                raise

        heartbeat_ms = task.config.get("heartbeat_timeout_ms")
        try:
            if heartbeat_ms:
                # A node that reports progress is alive; the timeout is on silence.
                result = await run_with_heartbeat(
                    asyncio.ensure_future(call()), reporter,
                    heartbeat_timeout_s=heartbeat_ms / 1000.0,
                    deadline_s=task.deadline_ms / 1000.0 if task.deadline_ms else None,
                )
            elif task.deadline_ms:
                result = await asyncio.wait_for(call(), timeout=task.deadline_ms / 1000.0)
            else:
                result = await coro
        except HeartbeatTimeoutError:
            raise
        except TimeoutError as exc:
            if exc in adapter_errors or not task.deadline_ms:
                raise
            source = f" ({task.deadline_source})" if task.deadline_source else ""
            raise TimeoutError(
                f"deadline exceeded: timed out after {task.deadline_ms / 1000:g} s{source}"
            ) from exc

        if not isinstance(result, ExecutionResult):
            result = ExecutionResult(artifacts=result)
        return result


def _reported_tool_calls(result: ExecutionResult) -> list[dict[str, Any]]:
    """The calls an adapter without ``supports_tool_call_log`` put on its output."""
    metadata = result.artifacts[0].metadata if result.artifacts else None
    return (metadata or {}).get("tool_calls") or []


def _validate_schema(
    result: ExecutionResult,
    output_schema: dict[str, Any],
    task: TaskNode,
    attempt: int,
    max_retries: int,
) -> Artifact | None:
    """Validate result against output schema.

    Returns a feedback Artifact for retry, or None if valid.
    Raises SchemaValidationError on final attempt failure.
    """
    from binex.runtime.schema_validator import validate_output

    if not result.artifacts:
        raise SchemaValidationError(
            f"Task {task.id} produced no artifacts; cannot validate against output schema"
        )
    content = result.artifacts[0].content
    validation = validate_output(content, output_schema)
    if validation.valid:
        # Deterministic repair fired: replace the fenced/prose-wrapped string
        # with clean JSON so downstream nodes receive valid data.
        if validation.repaired and isinstance(content, str):
            import json

            result.artifacts[0].content = json.dumps(validation.normalized)
        return None

    error_msg = "; ".join(validation.errors)
    if attempt < max_retries:
        return Artifact(
            id=f"art_{uuid.uuid4().hex[:12]}",
            run_id=task.run_id,
            type="feedback",
            content=(
                f"Schema validation failed: {error_msg}. "
                f"Please fix your output to match the required schema."
            ),
            lineage=Lineage(produced_by="schema_validator"),
        )
    raise SchemaValidationError(
        f"Output schema validation failed after "
        f"{max_retries} attempts: {error_msg}"
    )


def _backoff_delay(attempt: int, strategy: str) -> float:
    if strategy == "exponential":
        return float(min(2 ** (attempt - 1) * 0.1, 10.0))
    return 0.1  # fixed
