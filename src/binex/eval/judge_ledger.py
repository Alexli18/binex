"""Spend and budget for LLM-judge calls (#147).

Every judge call is recorded as a ``CostRecord(source="judge")`` under the task
id ``<node>::judge``: it counts toward the run's total and its budget, but not
toward the node's own cost (``cost_max``), so attaching a judge never changes
what a node is measured at.

Under a workflow budget the call is checked *before* it is made: the estimate
is reserved under a lock against what the run has spent plus what other judges
have already reserved, so concurrent judges cannot share the last of the budget.
With ``policy: stop`` a call that would exceed it is not made; with ``warn`` it
is made and logged. A model with no known price cannot be checked; it is called
and a warning is logged.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass

from binex.models.cost import BudgetConfig, CostRecord
from binex.models.judge_options import JudgeOptions
from binex.stores.execution_store import ExecutionStore

logger = logging.getLogger(__name__)

# A verdict line or a small JSON object: generous on purpose, the estimate only
# gates the call — the recorded cost is always the actual one. Reasoning models
# get REASONING_COMPLETION_TOKENS instead (model_catalog, #158).
JUDGE_COMPLETION_TOKENS = 80
# `verdict: last` asks for written reasoning before the verdict (#171).
JUDGE_REASONED_COMPLETION_TOKENS = 400

JUDGE_TASK_SUFFIX = "::judge"


def judge_task_id(node_id: str) -> str:
    """Task id under which a node's judge spend is recorded."""
    return f"{node_id}{JUDGE_TASK_SUFFIX}"


def judge_completion_tokens(model: str, options: JudgeOptions | None = None) -> int:
    """Completion tokens to expect from one judge call, capped by ``max_tokens``."""
    from binex.model_catalog import expected_completion_tokens

    reasoned = options is not None and options.verdict == "last"
    expected = expected_completion_tokens(
        model, JUDGE_REASONED_COMPLETION_TOKENS if reasoned else JUDGE_COMPLETION_TOKENS,
    )
    if options is not None and options.max_tokens is not None:
        return min(expected, options.max_tokens)
    return expected


def estimate_judge_cost(
    model: str, prompt_text: str, options: JudgeOptions | None = None,
) -> float | None:
    """Estimated cost of one judge call, or None when the model is unpriced."""
    # Lazy: cost_simulation imports litellm, which costs ~1.5s at CLI startup.
    from binex.cost_simulation import price_tokens
    from binex.trace.semantic_judge import count_tokens

    completion = judge_completion_tokens(model, options)
    return price_tokens(model, count_tokens(model, prompt_text), completion)


@dataclass(frozen=True)
class Reservation:
    """Outcome of :meth:`JudgeLedger.reserve`."""

    allowed: bool
    estimate: float = 0.0
    reason: str = ""


class JudgeLedger:
    """Records judge spend for one run and gates calls on its budget."""

    def __init__(
        self,
        exec_store: ExecutionStore,
        run_id: str,
        budget: BudgetConfig | None,
        *,
        prior_cost: float = 0.0,
    ) -> None:
        self._store = exec_store
        self._run_id = run_id
        self._budget = budget if budget is not None and budget.max_cost > 0 else None
        self._prior_cost = prior_cost
        self._lock = asyncio.Lock()
        self.reserved = 0.0
        self.spent = 0.0
        self.calls = 0
        self.retries = 0  # repeated requests after a transient failure (#171)
        self.exceeded = False  # a call was refused under policy "stop"

    def count_retry(self) -> None:
        self.retries += 1

    async def reserve(
        self, model: str, prompt_text: str, options: JudgeOptions | None = None,
    ) -> Reservation:
        """Check the budget for one call and hold its estimate until settled."""
        if self._budget is None:
            return Reservation(allowed=True)
        # May fetch the OpenRouter catalog (blocking I/O): off the event loop.
        estimate = await asyncio.to_thread(estimate_judge_cost, model, prompt_text, options)
        if estimate is None:
            logger.warning(
                "judge model %r has no known price; the call cannot be checked "
                "against the budget", model,
            )
            return Reservation(allowed=True)
        async with self._lock:
            summary = await self._store.get_run_cost_summary(self._run_id)
            spent = self._prior_cost + summary.total_cost + self.reserved
            limit = self._budget.max_cost
            if spent + estimate > limit:
                message = (
                    f"would exceed budget ${limit:.4f} "
                    f"(${spent:.4f} spent, est. ${estimate:.4f})"
                )
                if self._budget.policy == "stop":
                    self.exceeded = True
                    return Reservation(allowed=False, reason=f"judge skipped: {message}")
                logger.warning("judge call %s (policy: warn, calling anyway)", message)
            self.reserved += estimate
            return Reservation(allowed=True, estimate=estimate)

    async def settle(
        self, reservation: Reservation, *, task_id: str, model: str, response: object | None,
    ) -> None:
        """Record the actual spend of a call (if it returned) and free its hold."""
        try:
            if response is not None:
                from binex.cost_simulation import response_spend

                spend = response_spend(response, model)
                record = CostRecord(
                    id=f"cost_{uuid.uuid4().hex[:12]}",
                    run_id=self._run_id,
                    task_id=task_id,
                    cost=spend.cost or 0.0,
                    source="judge",
                    prompt_tokens=spend.prompt_tokens,
                    completion_tokens=spend.completion_tokens,
                    model=model,
                    provenance="litellm" if spend.cost is not None else "unpriced",
                )
                await self._store.record_cost(record)
                self.spent += record.cost
                self.calls += 1
        finally:
            if reservation.estimate:
                async with self._lock:
                    self.reserved = max(0.0, self.reserved - reservation.estimate)


__all__ = [
    "JUDGE_COMPLETION_TOKENS",
    "JudgeLedger",
    "Reservation",
    "estimate_judge_cost",
    "judge_completion_tokens",
    "judge_task_id",
]
