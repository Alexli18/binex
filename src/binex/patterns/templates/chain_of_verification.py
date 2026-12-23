"""Chain-of-Verification pattern: generate → extract_claims → verify_each → revise."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_chain

DEFAULT_PROMPTS = {
    "generate": "Generate initial response",
    "extract_claims": "Extract factual claims from the response",
    "verify_each": "Verify each claim for accuracy",
    "revise": "Revise the response correcting any inaccurate claims",
}


def expand_chain_of_verification(spec: PatternSpec) -> Expansion:
    """Expand chain-of-verification into generate → extract → verify → revise."""
    nodes, edges = make_chain(spec, DEFAULT_PROMPTS.items(), last_also_reads="generate")
    return nodes, edges, []
