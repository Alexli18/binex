"""AgentAdapter protocol — interface all agent backends must implement."""

from __future__ import annotations

from typing import Any, Protocol

from binex.models.agent import AgentHealth
from binex.models.artifact import Artifact
from binex.models.cost import CostRecord, ExecutionResult
from binex.models.task import TaskNode
from binex.models.workflow import NodeSpec

# Agent URI schemes handled by built-in adapters. Single source of truth: the
# dispatch table in `cli.adapter_registry` and the prefixes `PluginRegistry`
# reserves from plugins are both derived from this. They used to be separate
# literal lists and drifted — `cao` was dispatched but not reserved, so a plugin
# could claim `cao://` and be silently shadowed.
BUILTIN_AGENT_PREFIXES: frozenset[str] = frozenset(
    {"local", "llm", "human", "a2a", "cao"}
)


def adapter_settings(agent: str, node: NodeSpec) -> dict[str, Any] | None:
    """What an adapter for *agent* takes from the node when it is built.

    Nodes with the same agent share an adapter only if these are equal (#272).
    ``None``: the adapter takes everything from the task it executes.
    """
    prefix = agent.partition("://")[0]
    if prefix == "a2a":
        return {"routing": node.routing}
    if prefix == "cao":
        return {"cao": node.cao.model_dump() if node.cao else None}
    if prefix in BUILTIN_AGENT_PREFIXES:
        return None
    return {"config": node.config}


def literal_inputs(task: TaskNode) -> dict[str, Any]:
    """The inputs of the node that hold a value.

    The others (``${node.output}``) name an upstream node, whose output arrives
    as an artifact.
    """
    return {
        key: value for key, value in task.inputs.items()
        if not (isinstance(value, str) and "${" in value)
    }


class ChargedAdapterError(Exception):
    """An adapter call that failed after spending money (#157).

    Carries the spend so the dispatcher can record it: a failed call is still
    billed, and dropping it would under-report exactly the runs that failed.
    ``tool_calls`` are the calls made before the failure (#223), in the format of
    ``ExecutionRecord.tool_calls``.
    """

    def __init__(
        self, message: str, *, cost: CostRecord | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.cost = cost
        self.tool_calls = tool_calls


class AgentAdapter(Protocol):
    """Protocol for agent execution backends.

    Optional capabilities are declared with class attributes (absent = False):

    * ``supports_streaming`` — ``execute`` accepts ``stream=`` and
      ``stream_callback=`` keyword arguments;
    * ``supports_progress`` — ``execute`` accepts a ``progress=``
      :class:`~binex.runtime.progress.ProgressReporter`;
    * ``supports_tool_call_log`` — ``execute`` accepts a ``tool_calls=`` list and
      adds every tool call to it as it happens, so that the calls are known even
      when the attempt is stopped halfway (#224);
    * ``supports_cost_log`` — ``execute`` accepts a ``cost_log=`` list and, when it
      raises or is cancelled, adds what the attempt has cost until then, unless the
      exception is a :class:`ChargedAdapterError`, which carries it (#274).
    """

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> list[Artifact] | ExecutionResult:
        """Dispatch a task to an agent and return output artifacts or ExecutionResult."""
        ...

    async def cancel(self, task_id: str) -> None:
        """Cancel a running task (best-effort)."""
        ...

    async def health(self) -> AgentHealth:
        """Return the current health status of the agent."""
        ...
