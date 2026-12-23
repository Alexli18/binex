"""What the reference agents have in common."""

from __future__ import annotations

import uuid
from typing import Any

from binex.agents.common.llm_client import LLMClient
from binex.models.artifact import Artifact, Lineage


class ReferenceAgent:
    """Asks the model once and returns the answer as one artifact."""

    def __init__(self, client: LLMClient | None = None) -> None:
        self._client = client or LLMClient()

    @staticmethod
    def _result(
        type_: str, content: Any, task_id: str, run_id: str, input_artifacts: list[Artifact],
    ) -> list[Artifact]:
        return [
            Artifact(
                id=f"art_{uuid.uuid4().hex[:12]}",
                run_id=run_id,
                type=type_,
                content=content,
                lineage=Lineage(
                    produced_by=task_id,
                    derived_from=[a.id for a in input_artifacts],
                ),
            )
        ]
