"""Debate pattern template: parallel agents → collector → judge."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, ids_of, make_parallel, make_step

DEFAULT_PROMPTS = {
    "agent": "Argue your position on the topic",
    "collector": "Collect all arguments",
    "judge": "Evaluate arguments and render a verdict",
}


def expand_debate(spec: PatternSpec) -> Expansion:
    """Expand debate pattern into agent_1..N → collector → judge."""
    agents = make_parallel(spec, "agent", spec.config.get("agents", 2), DEFAULT_PROMPTS["agent"])
    collector = make_step(spec, "collector", DEFAULT_PROMPTS["collector"], ids_of(agents))
    judge = make_step(
        spec, "judge", DEFAULT_PROMPTS["judge"], [collector.id], outputs=spec.outputs or None,
    )
    nodes = [*agents, collector, judge]
    edges = [*((a.id, collector.id) for a in agents), (collector.id, judge.id)]

    rounds = spec.config.get("rounds", 1)
    if rounds <= 1:
        return nodes, edges, []
    return nodes, edges, [{
        "node_id": judge.id,
        "target": agents[0].id,
        "targets": ids_of(agents),
        "max_iterations": rounds,
        "when": "true",
    }]
