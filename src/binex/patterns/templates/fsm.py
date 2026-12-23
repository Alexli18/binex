"""FSM pattern template: one node per state, run once in the listed order."""

from __future__ import annotations

from binex.patterns.models import PatternSpec
from binex.patterns.templates._steps import Expansion, make_chain

DEFAULT_PROMPT_TEMPLATE = "{state_name}: Process this state"


def expand_fsm(spec: PatternSpec) -> Expansion:
    """Expand FSM pattern into a chain of state nodes."""
    raw = spec.config.get("states") or ["start", "end"]
    if isinstance(raw, str):  # the visual editor writes "plan, research, write"
        raw = [name.strip() for name in raw.split(",") if name.strip()]
    nodes, edges = make_chain(
        spec, [(state, DEFAULT_PROMPT_TEMPLATE.format(state_name=state)) for state in raw],
    )
    return nodes, edges, []
