"""Assertion model — post-execution contract checks on a node (issue #60).

An assertion is a *block-on* check evaluated after a node produces output. If it
fails, the node fails (like a schema-validation failure), so downstream nodes are
blocked. This turns a workflow into a regression safety net rather than a purely
diagnostic tool.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from binex.models.judge_options import JudgeOptions


class Assertion(BaseModel):
    """A single post-execution check on a node's output or metrics.

    A node may declare several assertions; every one must pass. Within one
    assertion, every declared check must pass (logical AND) for it to pass.
    """

    name: str | None = None
    # Content checks (evaluated against the node's primary output artifact)
    contains: str | None = None       # output must contain this substring
    lacks: str | None = None          # output must NOT contain this substring
    matches: str | None = None        # output must match this regex (re.search)
    equals: str | None = None         # output must equal this string exactly
    min_length: int | None = None     # output length floor
    max_length: int | None = None     # output length ceiling
    # Metric checks
    cost_max: float | None = None     # node cost ceiling (same unit as budgets)
    latency_max_ms: int | None = None  # node wall-clock ceiling in ms
    # LLM-as-judge
    judge: str | None = None          # rubric; the judge answers PASS/FAIL
    judge_model: str | None = None    # model for the judge (default resolved by runner)
    # How much of the output the judge sees (default: BINEX_JUDGE_MAX_CHARS or 8000).
    # A PASS on output longer than this is an error — the rest was never seen.
    judge_max_chars: int | None = Field(default=None, gt=0)
    # Model parameters, verdict position, retry and rate limit (#171)
    judge_options: JudgeOptions | None = None

    @model_validator(mode="after")
    def _at_least_one_check(self) -> Assertion:
        checks = (
            self.contains, self.lacks, self.matches, self.equals,
            self.min_length, self.max_length, self.cost_max,
            self.latency_max_ms, self.judge,
        )
        if all(c is None for c in checks):
            raise ValueError(
                "assertion must declare at least one check "
                "(contains/lacks/matches/equals/min_length/max_length/"
                "cost_max/latency_max_ms/judge)"
            )
        if self.judge_model is not None and self.judge is None:
            raise ValueError("judge_model requires a judge rubric")
        if self.judge_max_chars is not None and self.judge is None:
            raise ValueError("judge_max_chars requires a judge rubric")
        if self.judge_options is not None and self.judge is None:
            raise ValueError("judge_options requires a judge rubric")
        return self

    def label(self) -> str:
        """A short human label for reports."""
        if self.name:
            return self.name
        for field in (
            "contains", "lacks", "matches", "equals", "min_length",
            "max_length", "cost_max", "latency_max_ms", "judge",
        ):
            val = getattr(self, field)
            if val is not None:
                return f"{field}={val!r}" if field != "judge" else "judge"
        return "assertion"

    def describe_checks(self) -> list[str]:
        """Every declared check except the judge, e.g. ``contains 'Sources'``."""
        return [
            f"{field} {value!r}"
            for field in (
                "contains", "lacks", "matches", "equals", "min_length",
                "max_length", "cost_max", "latency_max_ms",
            )
            if (value := getattr(self, field)) is not None
        ]


class AssertionResult(BaseModel):
    """How one assertion of a node turned out, as stored with its execution (#181)."""

    name: str | None = None
    checks: list[str] = Field(default_factory=list)  # the plain checks, described
    status: Literal["passed", "failed", "unknown", "error"]
    # Why it did not pass; for a judge that was asked, its reason for a pass too.
    detail: str | None = None
    rubric: str | None = None          # set when the assertion has a judge
    judge_model: str | None = None
    # False: a plain check of the same assertion had already failed.
    judge_asked: bool | None = None
    judge_cost: float | None = None    # None: not asked, or the model has no known price
    # The run that this result comes from, when the node's output was reused.
    reused_from: str | None = None


__all__ = ["Assertion", "AssertionResult"]
