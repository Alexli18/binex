"""What every pattern template builds: one node per step of the pattern."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import pairwise
from typing import Any

from binex.models.workflow import NodeSpec
from binex.patterns.models import PatternSpec, StepConfig

# Steps, edges between them, and the loops back to an earlier step
Expansion = tuple[list[NodeSpec], list[tuple[str, str]], list[dict[str, Any]]]


def make_step(
    spec: PatternSpec,
    name: str,
    default_prompt: str,
    depends_on: list[str],
    *,
    inputs: dict[str, Any] | None = None,
    outputs: list[str] | None = None,
    rule: str = "",
) -> NodeSpec:
    """Node of step *name*, with the user's prompt and model for it if given.

    ``rule`` is added after the prompt, also after the user's own one.
    """
    own = spec.steps.get(name) or StepConfig()
    prompt = [spec.system_prompt, own.prompt or default_prompt, rule]
    return NodeSpec(
        id=f"{spec.id}.{name}",
        agent=own.model or spec.model,
        system_prompt="\n\n".join(part for part in prompt if part),
        depends_on=depends_on,
        inputs=inputs or {},
        outputs=["result"] if outputs is None else outputs,
        config={"_pattern_group": spec.id, "_pattern_type": spec.pattern},
        budget=spec.budget,
    )


def make_chain(
    spec: PatternSpec, steps: Iterable[tuple[str, str]], *, last_also_reads: str | None = None,
) -> tuple[list[NodeSpec], list[tuple[str, str]]]:
    """Steps that run one after another, given as (name, default prompt).

    ``last_also_reads`` names an earlier step whose output the last one gets too.
    """
    steps = list(steps)
    ids = [f"{spec.id}.{name}" for name, _ in steps]
    also = [f"{spec.id}.{last_also_reads}"] if last_also_reads else []
    nodes: list[NodeSpec] = []
    for i, (name, default_prompt) in enumerate(steps):
        last = i == len(steps) - 1
        nodes.append(make_step(
            spec, name, default_prompt,
            [*(also if last else []), ids[i - 1]] if i else list(spec.depends_on),
            inputs=None if i else spec.inputs,
            outputs=spec.outputs if last else None,
        ))
    edges = [*pairwise(ids), *((source, ids[-1]) for source in also)]
    return nodes, edges


def make_parallel(
    spec: PatternSpec, prefix: str, count: int, default_prompt: str,
) -> list[NodeSpec]:
    """``prefix_1`` .. ``prefix_N``: steps that all start from the pattern's inputs."""
    return [
        make_step(
            spec, f"{prefix}_{i}", default_prompt, list(spec.depends_on), inputs=spec.inputs,
        )
        for i in range(1, count + 1)
    ]


def ids_of(nodes: Sequence[NodeSpec]) -> list[str]:
    return [node.id for node in nodes]
