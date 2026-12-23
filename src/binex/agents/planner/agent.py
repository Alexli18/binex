"""PlannerAgent — decomposes a research query into subtasks via LLM."""

from __future__ import annotations

import json

from binex.agents.common.agent import ReferenceAgent
from binex.models.artifact import Artifact

SYSTEM_PROMPT = (
    "You are a research planner. Decompose the given research query into "
    "2-4 specific subtasks that can be researched independently. "
    "Return a JSON array of subtask strings. No extra text."
)


class PlannerAgent(ReferenceAgent):
    """Reference agent that creates an execution plan from a research query."""

    async def execute(
        self,
        task_id: str,
        run_id: str,
        input_artifacts: list[Artifact],
    ) -> list[Artifact]:
        query = self._extract_query(input_artifacts)
        raw = await self._client.complete_json(
            f"Research query: {query}",
            system=SYSTEM_PROMPT,
        )
        subtasks = self._parse_subtasks(raw)

        content = {"query": query, "subtasks": subtasks}

        return self._result("execution_plan", content, task_id, run_id, input_artifacts)

    def _extract_query(self, artifacts: list[Artifact]) -> str:
        for art in artifacts:
            if isinstance(art.content, str):
                return art.content
            if isinstance(art.content, dict) and "query" in art.content:
                return str(art.content["query"])
        return ""

    def _parse_subtasks(self, raw: str) -> list[str]:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(s) for s in parsed]
        except (json.JSONDecodeError, TypeError):
            pass
        return [line.strip() for line in raw.strip().splitlines() if line.strip()]
