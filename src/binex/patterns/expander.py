"""PatternExpander — finds pattern nodes in a WorkflowSpec and expands them."""

from __future__ import annotations

import copy
import logging
import re
from typing import TYPE_CHECKING, Any

from binex.models.task import RetryPolicy
from binex.models.workflow import BackEdge, WorkflowSpec, keep_credentials_owner
from binex.patterns.models import PatternSpec, StepConfig
from binex.patterns.templates import expand_pattern

if TYPE_CHECKING:
    from binex.models.workflow import NodeSpec

logger = logging.getLogger(__name__)

# Fields of a pattern node that the templates or this module turn into steps.
_BUILT_IN = {
    "id", "agent", "pattern", "system_prompt", "inputs", "outputs", "depends_on",
    "config", "budget",
}
# Copied to every step
_EVERY_STEP = (
    "when", "cache", "tools", "retry_policy", "deadline_ms", "heartbeat_timeout_ms",
    "fallbacks", "routing", "cao",
)
# They describe the pattern's result: copied to the step that writes it
_RESULT_STEP = ("output_schema", "repair")

# ``config`` keys that describe the pattern; the others are settings of its steps
_PATTERN_CONFIG = {
    "steps", "model", "rounds", "agents", "variants", "max_iterations", "max_workers", "states",
}

_REF_RE = re.compile(r"\$\{([\w-]+)\.([\w-]+)\}")

_DONE_INSTRUCTION = (
    "If nothing needs to be improved, reply with the single word {word}. "
    "Otherwise say what must be improved."
)


def expand_patterns(spec: WorkflowSpec) -> WorkflowSpec:
    """Find pattern nodes in spec, expand them into sub-DAG nodes."""
    patterns = {nid: node for nid, node in spec.nodes.items() if node.pattern}
    if not patterns:
        return spec

    nodes = {nid: node for nid, node in spec.nodes.items() if not node.pattern}
    exits: dict[str, str] = {}  # pattern id -> its last step
    outputs: dict[str, list[str]] = {}  # and the outputs of that step
    for node_id, node in patterns.items():
        steps = _expand_node(node_id, node)
        nodes.update({step.id: step for step in steps})
        exits[node_id] = steps[-1].id
        outputs[node_id] = steps[-1].outputs

    for node in nodes.values():
        _point_to_steps(node, exits, outputs)
    return spec.model_copy(update={"nodes": nodes})


def _expand_node(node_id: str, node: NodeSpec) -> list[NodeSpec]:
    """The steps of one pattern node, the one with the output last."""
    _refuse_unsupported(node_id, node)
    config = node.config or {}
    pattern = PatternSpec(
        id=node_id,
        pattern=node.pattern or "",
        model=node.agent,
        system_prompt=node.system_prompt or "",
        config=config,
        depends_on=node.depends_on or [],
        inputs=node.inputs or {},
        outputs=node.outputs or [],
        budget=node.budget,
    )
    names = [n.id.removeprefix(f"{node_id}.") for n in expand_pattern(pattern)[0]]
    pattern.steps = _step_configs(node_id, config.get("steps") or {}, names)
    steps, _edges, loops = expand_pattern(pattern)
    by_id = {step.id: step for step in steps}

    settings = {k: v for k, v in config.items() if k not in _PATTERN_CONFIG}
    for step, name in zip(steps, names, strict=True):
        step.config = {**copy.deepcopy(settings), **step.config}
        if step.agent != node.agent:
            keep_credentials_owner(step.config, node.agent)
        for field in _EVERY_STEP:
            setattr(step, field, copy.deepcopy(getattr(node, field)))
        own = pattern.steps.get(name)
        if own is not None and own.max_retries is not None:
            step.retry_policy = (step.retry_policy or RetryPolicy()).model_copy(
                update={"max_retries": own.max_retries},
            )

    for loop in loops:
        _add_loop(by_id[loop["node_id"]], loop)
    result_step = by_id[next((lp["returns"] for lp in loops if "returns" in lp), steps[-1].id)]
    for field in _RESULT_STEP:
        setattr(result_step, field, copy.deepcopy(getattr(node, field)))
    # Checked on the result, once the last round is over (#197)
    steps[-1].assertions = list(node.assertions)
    return steps


def _refuse_unsupported(node_id: str, node: NodeSpec) -> None:
    known = _BUILT_IN | {*_EVERY_STEP, *_RESULT_STEP, "assertions"}
    refused = [
        name for name, field in type(node).model_fields.items()
        if name not in known
        and getattr(node, name) != field.get_default(call_default_factory=True)
    ]
    if refused:
        raise ValueError(
            f"Node '{node_id}': a pattern node does not support: {', '.join(sorted(refused))}"
        )


def _step_configs(node_id: str, raw: Any, names: list[str]) -> dict[str, StepConfig]:
    """``config.steps`` per step. ``worker`` stands for every ``worker_N``."""
    if not isinstance(raw, dict):
        raise ValueError(f"Node '{node_id}': config.steps must be a mapping")
    groups = {name: re.sub(r"_\d+$", "", name) for name in names}
    unknown = sorted(set(map(str, raw)) - set(names) - set(groups.values()))
    # Left over after lowering the number of agents or workers
    numbered = {group for name, group in groups.items() if group != name}
    unused = [name for name in unknown if re.sub(r"_\d+$", "", name) in numbered]
    if unused:
        logger.warning("Node '%s': no such step, settings unused: %s", node_id, ", ".join(unused))
    if unknown := [name for name in unknown if name not in unused]:
        raise ValueError(
            f"Node '{node_id}': unknown step(s) in config.steps: {', '.join(unknown)}. "
            f"This pattern has: {', '.join(names)}"
        )
    try:
        given = {str(k): StepConfig.model_validate(v or {}) for k, v in raw.items()}
    except ValueError as exc:
        raise ValueError(f"Node '{node_id}': invalid config.steps: {exc}") from exc
    return {
        name: given.get(name) or given[group]
        for name, group in groups.items() if name in given or group in given
    }


def _add_loop(step: NodeSpec, loop: dict[str, Any]) -> None:
    """Make *step*, the last one, start the next round (``runtime/pattern_loop.py``)."""
    until = loop.get("until")
    step.config["_pattern_loop"] = {
        "targets": loop.get("targets") or [loop["target"]],
        "until": until,
        "returns": loop.get("returns"),
    }
    if until:
        instruction = _DONE_INSTRUCTION.format(word=until)
        step.system_prompt = f"{step.system_prompt}\n\n{instruction}"
    # A back-edge counts repetitions, a pattern counts rounds
    repeats = int(loop["max_iterations"]) - 1
    if repeats > 0:
        step.back_edge = BackEdge(
            target=loop["target"], when=loop["when"], max_iterations=repeats,
        )


def _point_to_steps(
    node: NodeSpec, exits: dict[str, str], outputs: dict[str, list[str]],
) -> None:
    """Replace references to a pattern with references to its last step (#205)."""
    def ref(match: re.Match[str]) -> str:
        step = exits.get(match[1])
        return f"${{{step}.{match[2]}}}" if step else match[0]

    def text(value: str) -> str:
        return _REF_RE.sub(ref, value)

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            for pattern_id, output in _REF_RE.findall(value):
                if pattern_id in exits and output not in outputs[pattern_id]:
                    raise ValueError(
                        f"Node '{node.id}': unknown output '{output}' on node '{pattern_id}'"
                    )
            return text(value)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    node.depends_on = [exits.get(dep, dep) for dep in (node.depends_on or [])]
    node.inputs = walk(node.inputs)
    if node.when:
        node.when = text(node.when)
    if node.back_edge:
        node.back_edge.when = text(node.back_edge.when)
    if node.foreach:
        node.foreach = exits.get(node.foreach, node.foreach)
