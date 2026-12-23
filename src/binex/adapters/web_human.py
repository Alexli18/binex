"""Web UI human interaction adapters.

These replace the CLI-based HumanApprovalAdapter and HumanInputAdapter
when workflows are executed through the Web UI. Instead of click.prompt(),
they publish SSE events and await browser responses via PendingPrompts.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from binex.adapters.human import content_text, human_artifact
from binex.models.agent import AgentHealth
from binex.models.artifact import Artifact
from binex.models.cost import ExecutionResult
from binex.models.task import TaskNode

logger = logging.getLogger(__name__)


def _for_browser(artifacts: list[Artifact]) -> list[dict[str, Any]]:
    return [
        {
            "id": a.id,
            "type": a.type,
            "content": content_text(a),
            "produced_by": a.lineage.produced_by if a.lineage else None,
        }
        for a in artifacts
    ]


class _WebHumanAdapter:
    """What the three adapters have in common."""

    def __init__(self, event_bus: Any, pending_prompts: Any) -> None:
        self._event_bus = event_bus
        self._pending = pending_prompts

    async def _ask(
        self, task: TaskNode, input_artifacts: list[Artifact], prompt_type: str, message: str,
    ) -> Any:
        """Show a prompt in the browser and wait for the response."""
        prompt_id = f"prompt_{uuid4().hex[:12]}"
        self._pending.register(prompt_id, metadata={
            "run_id": task.run_id,
            "node_id": task.node_id,
            "prompt_type": prompt_type,
        })
        await self._event_bus.publish(task.run_id, {
            "type": "human:prompt_needed",
            "prompt_id": prompt_id,
            "prompt_type": prompt_type,
            "node_id": task.node_id,
            "message": message,
            "artifacts": _for_browser(input_artifacts),
        })
        logger.info("Waiting for %s on node %s (prompt %s)", prompt_type, task.node_id, prompt_id)
        return await self._pending.wait(prompt_id)

    async def cancel(self, task_id: str) -> None:
        pass

    async def health(self) -> AgentHealth:
        return AgentHealth.ALIVE


class WebHumanApprovalAdapter(_WebHumanAdapter):
    """Web UI adapter for human approval gates.

    Publishes a ``human:prompt_needed`` SSE event and waits for
    the browser to POST a response via ``/api/v1/runs/{run_id}/respond``.
    """

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        response = await self._ask(
            task, input_artifacts, "approval", "Review and approve output from upstream nodes",
        )
        action = response.get("action", "reject")
        feedback_text = response.get("text", "")

        if action == "approve":
            return ExecutionResult(artifacts=[
                human_artifact(task, input_artifacts, "decision", "approved"),
            ])

        # Reject — include feedback
        artifacts = [
            human_artifact(task, input_artifacts, "decision", "rejected"),
        ]
        if feedback_text:
            artifacts.append(
                human_artifact(task, input_artifacts, "feedback", feedback_text)
            )
        return ExecutionResult(artifacts=artifacts)


class WebHumanInputAdapter(_WebHumanAdapter):
    """Web UI adapter for free-text human input.

    Publishes a ``human:prompt_needed`` SSE event with the system prompt
    and waits for the browser to POST a text response.
    """

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        response = await self._ask(
            task, input_artifacts, "input", task.system_prompt or "Enter your input",
        )
        text = response.get("text", "")

        return ExecutionResult(artifacts=[
            human_artifact(task, input_artifacts, "human_input", text),
        ])


class WebHumanOutputAdapter(_WebHumanAdapter):
    """Web UI adapter for displaying workflow output to the user.

    Publishes a ``human:output`` SSE event with the collected results.
    Does NOT wait for user response — just displays and passes through.
    """

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
    ) -> ExecutionResult:
        label = task.system_prompt or "Workflow Output"

        await self._event_bus.publish(task.run_id, {
            "type": "human:output",
            "node_id": task.node_id,
            "label": label,
            "artifacts": _for_browser(input_artifacts),
        })

        combined = "\n\n".join(content_text(a) for a in input_artifacts)
        return ExecutionResult(artifacts=[
            human_artifact(task, input_artifacts, "human_output", combined),
        ])
