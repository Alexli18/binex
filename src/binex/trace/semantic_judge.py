"""LLM judge + cost estimation for semantic diff (#71).

Binex spending the user's tokens is opt-in and never silent: the CLI shows an
estimated cost *before* any call. The judge runs at temperature 0 with a narrow
rubric and reports a per-question confidence, so a verdict is stable and
auditable rather than a coin-flip.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from binex.trace.semantic_diff import QUESTIONS

logger = logging.getLogger(__name__)

# Roughly the size of one judge reply; used only for the pre-flight estimate.
_COMPLETION_TOKENS_PER_CALL = 160
_CHARS_PER_TOKEN = 4  # coarse fallback when the tokenizer is unavailable

_SYSTEM = (
    "You compare two versions (A and B) of an automated step's output and report "
    "whether specific aspects changed. Answer ONLY with a JSON object of the form:\n"
    '{"structure": {"changed": true/false, "confidence": "high|medium|low", '
    '"reason": "<short>"}, "facts": {...}, "tone_format": {...}}\n'
    "Be strict: 'changed' means a real difference in that aspect, not mere "
    "rewording. Keep reasons under 15 words."
)


def _build_user_prompt(content_a: str, content_b: str, max_chars: int) -> str:
    a = content_a[:max_chars]
    b = content_b[:max_chars]
    questions = "\n".join(f"- {q['key']}: {q['ask']}" for q in QUESTIONS)
    return (
        f"Questions:\n{questions}\n\n"
        f"=== A ===\n{a}\n\n=== B ===\n{b}\n\n"
        "Return the JSON object now."
    )


def count_tokens(model: str, text: str) -> int:
    """Best-effort token count for ``text`` on ``model`` (coarse fallback)."""
    try:
        import litellm

        from binex.llm_runtime import quiet_litellm
        quiet_litellm()

        return int(litellm.token_counter(model=model, text=text))
    except Exception:
        return max(1, len(text) // _CHARS_PER_TOKEN)


@dataclass
class CostEstimate:
    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost: float | None  # None when the model is unpriced
    reasoning: bool = False  # completion budgeted for a reasoning model (#158)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def estimate_cost(
    pairs: list[tuple[str, str, str]], model: str, *, max_chars: int = 6000,
) -> CostEstimate:
    """Estimate the token/dollar cost of judging every changed pair."""
    from binex.cost_simulation import price_tokens

    prompt_tokens = 0
    for _node, a, b in pairs:
        prompt = _SYSTEM + _build_user_prompt(a, b, max_chars)
        prompt_tokens += count_tokens(model, prompt)
    from binex.model_catalog import expected_completion_tokens, is_reasoning_model

    per_call = expected_completion_tokens(model, _COMPLETION_TOKENS_PER_CALL)
    completion_tokens = len(pairs) * per_call
    cost = price_tokens(model, prompt_tokens, completion_tokens)
    return CostEstimate(
        calls=len(pairs),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost=cost,
        reasoning=is_reasoning_model(model),
    )


@dataclass
class SemanticSpend:
    """What a semantic judge actually spent (#147), next to the estimate.

    ``cost`` is None once any call had no known price: the total is then
    unknown, and is never shown as free.
    """

    model: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, response: object) -> None:
        from binex.cost_simulation import response_spend

        spend = response_spend(response, self.model)
        self.calls += 1
        self.prompt_tokens += spend.prompt_tokens or 0
        self.completion_tokens += spend.completion_tokens or 0
        if spend.cost is None or self.cost is None:
            self.cost = None
        else:
            self.cost += spend.cost

    def to_json(self) -> dict[str, Any]:
        """Same keys as the pre-flight estimate, so the UI can show both."""
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost": self.cost,
            "model": self.model,
        }

    def describe(self) -> str:
        cost = (
            f"actual cost ${self.cost:.6f}" if self.cost is not None
            else "actual cost unknown (unpriced model)"
        )
        return f"{self.calls} judge call(s) on '{self.model}', {self.total_tokens} tokens, {cost}"


class SemanticJudge:
    """A temperature-0 judge that answers the narrow rubric questions.

    Callable as a ``SemanticJudgeFn``. Any error (or unparseable reply) yields
    an empty answer dict, which the analysis layer treats conservatively
    (assumes the aspect changed). Every call that returned is added to
    :attr:`spend`, including one whose reply could not be parsed.
    """

    def __init__(self, model: str, *, max_chars: int = 6000) -> None:
        self.model = model
        self.max_chars = max_chars
        self.spend = SemanticSpend(model=model)

    async def __call__(self, content_a: str, content_b: str) -> dict[str, dict[str, Any]]:
        import litellm

        from binex.llm_runtime import quiet_litellm
        from binex.runtime.json_repair import repair_json_text
        quiet_litellm()

        model = self.model
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": _build_user_prompt(content_a, content_b, self.max_chars)},
        ]
        try:
            resp = await litellm.acompletion(
                model=model, messages=messages, temperature=0,
            )
        except Exception as exc:  # noqa: BLE001 — never crash the diff
            logger.warning("semantic judge call failed (%s): %s", model, exc)
            return {}
        self.spend.add(resp)
        try:
            reply = resp["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            logger.warning("semantic judge reply had no content (%s): %s", model, exc)
            return {}

        repaired = repair_json_text(reply)
        if repaired is None:
            logger.warning("semantic judge reply was not JSON: %r", reply[:120])
            return {}
        try:
            parsed = json.loads(repaired)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


def make_semantic_judge(model: str, *, max_chars: int = 6000) -> SemanticJudge:
    """Build the judge for ``diff --semantic`` / ``bisect --semantic``."""
    return SemanticJudge(model, max_chars=max_chars)


def semantic_spend_json(judge: object) -> dict[str, Any] | None:
    """The judge's actual spend as JSON, or None for a judge that does not
    track it (test stubs, custom callables)."""
    spend = getattr(judge, "spend", None)
    return spend.to_json() if isinstance(spend, SemanticSpend) else None


__all__ = [
    "CostEstimate",
    "SemanticJudge",
    "SemanticSpend",
    "count_tokens",
    "estimate_cost",
    "make_semantic_judge",
    "semantic_spend_json",
]
