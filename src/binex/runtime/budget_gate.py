"""Keep nodes that start together within the workflow budget (#150).

The run loop compares the budget with what is already *spent*, so nodes that were
ready at the same moment all started against the same remainder. Under
``policy: stop`` a node now starts only if its estimated cost fits next to the
estimates of the nodes that are still running. The others wait until those
finish and their real cost is known; they are not skipped.

An estimate never stops a run: with no estimated cost in flight, one node starts
whether it fits or not. A wrong estimate can only make the run slower.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from binex.graph.scheduler import Scheduler
from binex.models.artifact import Artifact
from binex.models.cost import NodeBudget
from binex.models.workflow import NodeSpec, WorkflowSpec

logger = logging.getLogger(__name__)

# Completion length of a node without `max_tokens`. High on purpose: the limit
# is a hard one, and too low a number lets nodes overshoot it together.
DEFAULT_COMPLETION_TOKENS = 4096

# No price per call. Local code can report a cost: set `cost.estimate` for it
_FREE_SCHEMES = {"local", "human", "cao", "internal"}


def estimate_node_cost(node: NodeSpec, inputs: list[Artifact]) -> float | None:
    """Estimated cost of one execution, or None if nothing is known about it.

    In this order: the node's ``cost.estimate``; for ``llm://`` the price of its
    prompt plus ``max_tokens``; the node's own ``budget``. Tool rounds, retries
    and judges are not included. May fetch prices (blocking).
    """
    if node.cost is not None:
        return node.cost.estimate
    scheme, _, model = node.agent.partition("://")
    if scheme == "llm":
        # Lazy: both import litellm, which is slow at CLI startup
        from binex.cost_simulation import price_tokens
        from binex.trace.semantic_judge import count_tokens

        prompt = "\n".join([
            node.system_prompt or "",
            *(str(value) for value in node.inputs.values()),
            *(str(art.content) for art in inputs),
        ])
        completion = int(node.config.get("max_tokens") or DEFAULT_COMPLETION_TOKENS)
        price = price_tokens(model, count_tokens(model, prompt), completion)
        if price is not None:
            return price
    if isinstance(node.budget, NodeBudget):
        return node.budget.max_cost
    if node.budget is not None:
        return float(node.budget)
    return 0.0 if scheme in _FREE_SCHEMES else None


class BudgetGate:
    """Decides which ready nodes of one run may start now."""

    def __init__(self, spec: WorkflowSpec, limit: float) -> None:
        self._spec = spec
        self._limit = limit
        self._waiting: dict[str, float] = {}
        self._running: dict[str, float] = {}
        self._warned: set[str] = set()

    async def admit(
        self,
        ready: list[str],
        scheduler: Scheduler,
        *,
        spent: float,
        reserved: float,
        inputs_of: Callable[[str], list[Artifact]],
    ) -> list[str]:
        """The nodes of *ready* that fit into the budget, in workflow order.

        *spent* is the recorded cost, *reserved* what judges hold (#147).
        """
        self._running = {n: est for n, est in self._running.items() if n in scheduler.running}
        in_flight = sum(self._running.values())
        order = {nid: i for i, nid in enumerate(self._spec.nodes)}
        admitted: list[str] = []
        for nid in sorted(ready, key=order.__getitem__):
            if nid not in self._waiting:
                self._waiting[nid] = await self._estimate(nid, inputs_of(nid))
            estimate = self._waiting[nid]
            fits = spent + reserved + in_flight + estimate <= self._limit
            if estimate and in_flight and not fits:
                logger.info(
                    "Node '%s' waits for running nodes: est. $%.4f does not fit into the "
                    "budget of $%.4f ($%.4f spent, est. $%.4f in flight)",
                    nid, estimate, self._limit, spent, in_flight,
                )
                continue
            in_flight += estimate
            self._running[nid] = self._waiting.pop(nid)
            admitted.append(nid)
        return admitted

    async def _estimate(self, node_id: str, inputs: list[Artifact]) -> float:
        node = self._spec.nodes[node_id]
        if node.agent.startswith("llm://") and node.cost is None:
            from binex.llm_runtime import load_litellm

            await load_litellm()
        estimate = await asyncio.to_thread(estimate_node_cost, node, inputs)
        if estimate is None and node.agent not in self._warned:
            self._warned.add(node.agent)
            logger.warning(
                "The cost of %s is not known in advance, so its nodes can exceed the "
                "budget together. Set `cost: {estimate: ...}` on them to prevent it.",
                node.agent,
            )
        return estimate or 0.0


__all__ = ["DEFAULT_COMPLETION_TOKENS", "BudgetGate", "estimate_node_cost"]
