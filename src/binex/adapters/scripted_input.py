"""ScriptedInputAdapter — non-interactive replacement for HumanInputAdapter."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from binex.adapters.human import HumanOutputAdapter
from binex.models.agent import AgentHealth
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import ExecutionResult
from binex.models.task import TaskNode

if TYPE_CHECKING:
    from binex.models.workflow import WorkflowSpec
    from binex.runtime.dispatcher import Dispatcher


class ScriptedInputAdapter:
    """Returns preset values instead of calling click.prompt.

    Used by the eval runner and the MCP run_workflow tool to drive
    ``human://`` nodes non-interactively.

    Resolution order:
    1. ``inputs[task.node_id]`` — exact node-id match.
    2. Single-entry ``inputs`` when the workflow has exactly one human node
       (unnamed fallback).
    3. ``ValueError`` if no value can be resolved.
    """

    def __init__(self, inputs: dict[str, str]) -> None:
        self._inputs = inputs

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        value = self._resolve(task.node_id)
        artifact = Artifact(
            id=f"art_{uuid4().hex[:12]}",
            run_id=task.run_id,
            type="human_input",
            content=value,
            lineage=Lineage(
                produced_by=task.node_id,
                derived_from=[a.id for a in input_artifacts],
            ),
        )
        return ExecutionResult(artifacts=[artifact])

    def _resolve(self, node_id: str) -> str:
        if node_id in self._inputs:
            return self._inputs[node_id]
        if len(self._inputs) == 1:
            return next(iter(self._inputs.values()))
        raise ValueError(
            f"no preset value for node '{node_id}', which asks a person: "
            f"add one to 'inputs' (given: {list(self._inputs)})"
        )

    async def cancel(self, task_id: str) -> None:
        pass

    async def health(self) -> AgentHealth:
        return AgentHealth.ALIVE


def script_human_nodes(
    dispatcher: Dispatcher, spec: WorkflowSpec, inputs: dict[str, str],
) -> None:
    """Answer the questions of *spec* from *inputs*: nobody sits at the terminal.

    ``human://output`` asks nothing. It returns the result, as always (#271).
    """
    scripted = ScriptedInputAdapter(inputs)
    for agent in {n.agent for n in spec.nodes.values() if n.agent.startswith("human://")}:
        dispatcher.register_adapter(
            agent, HumanOutputAdapter(show=False) if agent == "human://output" else scripted,
        )


__all__ = ["ScriptedInputAdapter", "script_human_nodes"]
