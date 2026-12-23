"""Reflexion pattern template: actor → reflector with back-edge."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_step

DEFAULT_PROMPTS = {
    "actor": "Attempt the task",
    "reflector": "Reflect on the attempt and say how to improve it",
}


def expand_reflexion(spec: PatternSpec) -> Expansion:
    """Expand reflexion pattern into actor → reflector with back-edge."""
    actor = make_step(
        spec, "actor", DEFAULT_PROMPTS["actor"], list(spec.depends_on), inputs=spec.inputs,
    )
    reflector = make_step(
        spec, "reflector", DEFAULT_PROMPTS["reflector"], [actor.id],
        outputs=spec.outputs or None,
    )
    return [actor, reflector], [(actor.id, reflector.id)], [{
        "node_id": reflector.id,
        "target": actor.id,
        "max_iterations": spec.config.get("max_iterations", 3),
        "when": "true",
        "until": "DONE",
        "returns": actor.id,
    }]
