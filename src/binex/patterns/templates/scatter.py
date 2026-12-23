"""Scatter pattern template: mapper → worker_1..N (parallel) → reducer."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, ids_of, make_step

# Added to custom prompts too: without a number, all workers do the same work
NO_SUB_TASK = "NO SUB-TASK"
SPLIT_RULES = {
    "mapper": "Number the sub-tasks, starting from 1. There can be at most {n}.",
    "worker": (
        "You are worker {i} of {n}. Do only sub-task number {i} of the list you receive. "
        "If the list has no such number, reply " + NO_SUB_TASK + "."
    ),
    "reducer": "Ignore the results that say " + NO_SUB_TASK + ".",
}

DEFAULT_PROMPTS = {
    "mapper": "Split the input into sub-tasks",
    "worker": "Process the assigned sub-task",
    "reducer": "Combine all worker results",
}


def expand_scatter(spec: PatternSpec) -> Expansion:
    """Expand scatter pattern into mapper → workers → reducer."""
    n = spec.config.get("max_workers", 10)
    mapper = make_step(
        spec, "mapper", DEFAULT_PROMPTS["mapper"], list(spec.depends_on),
        inputs=spec.inputs, rule=SPLIT_RULES["mapper"].format(n=n),
    )
    workers = [
        make_step(
            spec, f"worker_{i}", DEFAULT_PROMPTS["worker"], [mapper.id],
            rule=SPLIT_RULES["worker"].format(i=i, n=n),
        )
        for i in range(1, n + 1)
    ]
    reducer = make_step(
        spec, "reducer", DEFAULT_PROMPTS["reducer"], ids_of(workers),
        outputs=spec.outputs or None, rule=SPLIT_RULES["reducer"],
    )
    edges = [edge for w in workers for edge in ((mapper.id, w.id), (w.id, reducer.id))]
    return [mapper, *workers, reducer], edges, []
