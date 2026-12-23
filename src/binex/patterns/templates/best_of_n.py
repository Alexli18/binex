"""Best-of-N pattern template: parallel variants → judge."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, ids_of, make_parallel, make_step

DEFAULT_PROMPTS = {
    "variant": "Generate a solution",
    "judge": "Compare all variants and select the best one",
}


def expand_best_of_n(spec: PatternSpec) -> Expansion:
    """Expand best-of-N pattern into variant_1..N → judge."""
    variants = make_parallel(
        spec, "variant", spec.config.get("variants", 3), DEFAULT_PROMPTS["variant"],
    )
    judge = make_step(
        spec, "judge", DEFAULT_PROMPTS["judge"], ids_of(variants), outputs=spec.outputs or None,
    )
    return [*variants, judge], [(v.id, judge.id) for v in variants], []
