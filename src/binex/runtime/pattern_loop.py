"""Rounds of a repeating pattern: ``rounds`` of critic and debate, reflexion,
plan_execute (#204).

``patterns/expander.py`` marks the last step with ``config["_pattern_loop"]``:

- ``targets``: the steps that start the next round;
- ``until``: the reply of the last step that ends the loop early;
- ``returns``: the step whose output is the pattern's result. In reflexion the
  last step only reviews, and its reply ("DONE") is of no use to the next node.
"""

from __future__ import annotations

import uuid
from typing import Any

from binex.models.artifact import Artifact, Lineage
from binex.models.workflow import NodeSpec


def pattern_loop(node: NodeSpec) -> dict[str, Any] | None:
    """The loop that ends with this node, or None."""
    loop = node.config.get("_pattern_loop")
    return loop if isinstance(loop, dict) else None


def says(content: Any, word: str) -> bool:
    """Is *word* alone on the first or the last line? "Not DONE yet" is not."""
    lines = [line.strip(" \t*_#`.!\"'") for line in str(content).splitlines()]
    lines = [line for line in lines if line]
    return bool(lines) and word in (lines[0], lines[-1])


def is_last_round(node: NodeSpec, repeats: int, reply: list[Artifact]) -> bool:
    """Is the loop over after this *reply*? True for a node without a loop."""
    loop = pattern_loop(node)
    if loop is None or node.back_edge is None or repeats >= node.back_edge.max_iterations:
        return True
    return bool(loop["until"]) and any(says(a.content, loop["until"]) for a in reply)


def pattern_result(
    node: NodeSpec, node_id: str, reply: list[Artifact],
    node_artifacts: dict[str, list[Artifact]],
) -> list[Artifact] | None:
    """The output of the ``returns`` step as this node's own; None to keep *reply*."""
    loop = pattern_loop(node)
    found = node_artifacts.get(loop["returns"], []) if loop and loop["returns"] else []
    if not found or not reply:
        return None
    return [
        Artifact(
            id=f"art_{uuid.uuid4().hex[:12]}",
            run_id=reply[0].run_id,
            type=art.type,
            content=art.content,
            # Model, tool calls: of the call that was made here, the review
            metadata={**(reply[0].metadata or {}), "review": str(reply[0].content)},
            lineage=Lineage(
                produced_by=node_id, derived_from=[art.id, *(a.id for a in reply)],
            ),
        )
        for art in found
    ]


def next_round_inputs(
    loop: dict[str, Any], node_id: str, node_artifacts: dict[str, list[Artifact]],
) -> list[Artifact]:
    """What the next round starts from: the last result and, if any, its review."""
    reply = node_artifacts.get(node_id, [])
    if not loop["returns"]:
        return [a.model_copy(update={"type": "previous_round"}) for a in reply]
    attempt = node_artifacts.get(loop["returns"], [])
    return [
        *(a.model_copy(update={"type": "previous_round"}) for a in attempt),
        *(a.model_copy(update={"type": "feedback"}) for a in reply),
    ]


__all__ = ["is_last_round", "next_round_inputs", "pattern_loop", "pattern_result", "says"]
