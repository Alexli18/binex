"""Critic pattern template: draft -> critique -> refine expansion."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_chain

DEFAULT_PROMPTS = {
    "draft": "Based on the input, produce a thorough draft.",
    "critique": "Review the draft. List specific weaknesses, gaps, and errors.",
    "refine": "Revise the draft addressing each critique point.",
}


def expand_critic(spec: PatternSpec) -> Expansion:
    """Expand critic pattern into draft -> critique -> refine nodes."""
    nodes, edges = make_chain(spec, DEFAULT_PROMPTS.items(), last_also_reads="draft")
    rounds = spec.config.get("rounds", 1)
    if rounds <= 1:
        return nodes, edges, []
    return nodes, edges, [{
        "node_id": f"{spec.id}.refine",
        "target": f"{spec.id}.draft",
        "max_iterations": rounds,
        "when": "true",
    }]
