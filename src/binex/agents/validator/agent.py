"""ValidatorAgent — deduplicates and validates research findings."""

from __future__ import annotations

import json
from typing import Any

from binex.agents.common.agent import ReferenceAgent
from binex.models.artifact import Artifact

SYSTEM_PROMPT = (
    "You are a research validator. Given multiple sets of research findings, "
    "deduplicate, verify consistency, and rate confidence. "
    "Return JSON with 'validated_findings' (array of strings), "
    "'duplicates_removed' (integer), and 'confidence_scores' "
    "(object mapping finding to a score between 0 and 1). No extra text."
)


class ValidatorAgent(ReferenceAgent):
    """Reference agent that validates and deduplicates research results."""

    async def execute(
        self,
        task_id: str,
        run_id: str,
        input_artifacts: list[Artifact],
    ) -> list[Artifact]:
        combined = self._combine_findings(input_artifacts)
        raw = await self._client.complete_json(
            f"Validate and deduplicate these research findings:\n{json.dumps(combined)}",
            system=SYSTEM_PROMPT,
        )
        content = self._parse_validation(raw)

        return self._result("validated_results", content, task_id, run_id, input_artifacts)

    def _combine_findings(self, artifacts: list[Artifact]) -> list[dict[str, Any]]:
        results = []
        for art in artifacts:
            if isinstance(art.content, dict) and "findings" in art.content:
                results.append(art.content)
            elif isinstance(art.content, str):
                results.append({"findings": [art.content], "sources": []})
        return results

    def _parse_validation(self, raw: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {
                    "validated_findings": parsed.get("validated_findings", []),
                    "duplicates_removed": parsed.get("duplicates_removed", 0),
                    "confidence_scores": parsed.get("confidence_scores", {}),
                }
        except (json.JSONDecodeError, TypeError):
            pass
        return {
            "validated_findings": [raw.strip()],
            "duplicates_removed": 0,
            "confidence_scores": {},
        }
