"""Plan-Execute pattern: planner → executor → verifier with back-edge."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_chain

DEFAULT_PROMPTS = {
    "planner": "Create a step-by-step plan",
    "executor": "Execute the plan",
    "verifier": "Verify the execution results",
}


def expand_plan_execute(spec: PatternSpec) -> Expansion:
    """Expand plan-execute into planner → executor → verifier with back-edge."""
    nodes, edges = make_chain(spec, DEFAULT_PROMPTS.items(), last_also_reads="planner")
    return nodes, edges, [{
        "node_id": f"{spec.id}.verifier",
        "target": f"{spec.id}.planner",
        "max_iterations": spec.config.get("max_iterations", 3),
        "when": "true",
        "until": "DONE",
        "returns": f"{spec.id}.executor",
    }]
