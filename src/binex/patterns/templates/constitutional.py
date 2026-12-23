"""Constitutional pattern template: generate → critique_principles → revise."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_chain

DEFAULT_PROMPTS = {
    "generate": "Generate initial response",
    "critique_principles": "Evaluate against constitutional principles",
    "revise": "Revise to address principle violations",
}


def expand_constitutional(spec: PatternSpec) -> Expansion:
    """Expand constitutional pattern into generate → critique_principles → revise."""
    nodes, edges = make_chain(spec, DEFAULT_PROMPTS.items(), last_also_reads="generate")
    return nodes, edges, []
