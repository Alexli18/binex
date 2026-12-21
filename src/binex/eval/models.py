"""Pydantic v2 models for the eval subsystem."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class EvalThresholds(BaseModel):
    """Comparison thresholds — None means the threshold is not enforced.

    Shared by both eval entry points (``binex eval run`` suites and
    ``binex eval golden``). Cost and latency limits apply to the *signed*
    delta (current minus baseline): only a regression can exceed them, so a
    cheaper or faster run never fails a cost or latency gate.
    """

    min_similarity: float | None = None
    max_cost_delta: float | None = None
    max_latency_delta_ms: float | None = None

    @field_validator("min_similarity")
    @classmethod
    def _check_similarity(cls, v: float | None) -> float | None:
        if v is not None and not (0.0 <= v <= 1.0):
            raise ValueError("min_similarity must be between 0.0 and 1.0")
        return v

    @field_validator("max_cost_delta")
    @classmethod
    def _check_cost(cls, v: float | None) -> float | None:
        if v is not None and v < 0:
            raise ValueError("max_cost_delta must be >= 0")
        return v

    @field_validator("max_latency_delta_ms")
    @classmethod
    def _check_latency(cls, v: float | None) -> float | None:
        if v is not None and v < 0:
            raise ValueError("max_latency_delta_ms must be >= 0")
        return v


def threshold_violations(
    thresholds: EvalThresholds,
    *,
    similarity: float | None,
    cost_delta: float | None,
    latency_delta_ms: float | None,
) -> list[str]:
    """Describe every threshold the comparison exceeds (empty = within tolerance).

    Deltas are signed (current minus baseline). Improvements are negative and
    never violate a ``max_*`` limit.
    """
    out: list[str] = []
    if thresholds.min_similarity is not None and similarity is not None:
        if similarity < thresholds.min_similarity:
            out.append(f"min_similarity: {similarity:.4f} < {thresholds.min_similarity}")
    if thresholds.max_cost_delta is not None and cost_delta is not None:
        if cost_delta > thresholds.max_cost_delta:
            out.append(f"max_cost_delta: {cost_delta:+.6f} > {thresholds.max_cost_delta}")
    if thresholds.max_latency_delta_ms is not None and latency_delta_ms is not None:
        if latency_delta_ms > thresholds.max_latency_delta_ms:
            out.append(
                f"max_latency_delta_ms: {latency_delta_ms:+.0f} > "
                f"{thresholds.max_latency_delta_ms:g}"
            )
    return out


class EvalAssert(BaseModel):
    """A single assertion on a case's output."""

    type: Literal["contains", "not_contains", "regex", "json_path", "llm_judge"]
    node: str | None = None

    # contains / not_contains
    value: str | None = None

    # regex
    pattern: str | None = None

    # json_path
    path: str | None = None
    exists: bool = True

    # llm_judge
    prompt: str | None = None
    model: str | None = None
    # How much of the output the judge sees (default: BINEX_JUDGE_MAX_CHARS or 8000).
    max_chars: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_per_type(self) -> EvalAssert:
        t = self.type
        if t in ("contains", "not_contains") and self.value is None:
            raise ValueError(f"Assert of type '{t}' requires 'value'")
        if t == "regex" and self.pattern is None:
            raise ValueError("Assert of type 'regex' requires 'pattern'")
        if t == "json_path" and self.path is None:
            raise ValueError("Assert of type 'json_path' requires 'path'")
        if self.max_chars is not None and t != "llm_judge":
            raise ValueError("'max_chars' applies only to asserts of type 'llm_judge'")
        if t == "llm_judge":
            if self.prompt is None:
                raise ValueError("Assert of type 'llm_judge' requires 'prompt'")
            if self.model is None:
                raise ValueError("Assert of type 'llm_judge' requires 'model'")
        return self


class EvalCase(BaseModel):
    """A single test case within an eval suite."""

    id: str
    inputs: dict[str, str] = Field(default_factory=dict)
    thresholds: EvalThresholds | None = None
    asserts: list[EvalAssert] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, v: str) -> str:
        if not v:
            raise ValueError("Case 'id' must be non-empty")
        return v


class EvalSuite(BaseModel):
    """Complete eval suite loaded from YAML."""

    name: str
    workflow: str
    thresholds: EvalThresholds = Field(default_factory=EvalThresholds)
    cases: list[EvalCase]

    @field_validator("name")
    @classmethod
    def _non_empty_name(cls, v: str) -> str:
        if not v:
            raise ValueError("Suite 'name' must be non-empty")
        return v

    @field_validator("workflow")
    @classmethod
    def _non_empty_workflow(cls, v: str) -> str:
        if not v:
            raise ValueError("Suite 'workflow' must be non-empty")
        return v

    @field_validator("cases")
    @classmethod
    def _validate_cases(cls, cases: list[EvalCase]) -> list[EvalCase]:
        if not cases:
            raise ValueError("Eval suite must define at least one case")
        seen: set[str] = set()
        for case in cases:
            if case.id in seen:
                raise ValueError(f"Duplicate case id '{case.id}'")
            seen.add(case.id)
        return cases


class AssertResult(BaseModel):
    """Result of evaluating a single EvalAssert."""

    assert_index: int
    type: str
    status: Literal["passed", "failed", "unknown", "error"]
    reason: str


TrialOutcome = Literal["pass", "fail", "error", "unknown"]


class EvalTrialResult(BaseModel):
    """One run of a case (#151). A case run once has exactly one trial.

    ``outcome``: ``pass`` (the run passed the case), ``fail`` (an assert failed,
    a threshold was violated or the run did not complete), ``unknown`` (it
    failed only on asserts whose judge could not decide), ``error`` (no run, or
    an assert could not be evaluated) — kept apart from failures.
    """

    trial: int
    outcome: TrialOutcome
    run_id: str | None = None
    similarity: float | None = None
    cost: float | None = None
    judge_cost: float | None = None
    cost_delta: float | None = None
    latency_delta_ms: int | None = None
    violated_thresholds: list[str] = Field(default_factory=list)
    assert_results: list[AssertResult] = Field(default_factory=list)
    error: str | None = None


class EvalCaseResult(BaseModel):
    """Result of running a single eval case.

    With several trials (#151), the run-level fields (run_id, similarity,
    deltas, assert_results, error) are those of the last trial, ``cost`` and
    ``judge_cost`` are summed over trials, and ``verdict`` comes from
    ``pass_rate`` against the suite run's minimum pass rate.
    """

    case_id: str
    verdict: Literal["pass", "fail", "no_baseline"]
    run_id: str | None = None
    baseline_run_id: str | None = None
    similarity: float | None = None
    cost: float | None = None  # actual cost of this case's run, judges included
    judge_cost: float | None = None  # of which LLM judges (node + suite asserts, #147)
    cost_delta: float | None = None  # signed: current minus baseline (negative = cheaper)
    latency_delta_ms: int | None = None  # signed: current minus baseline (negative = faster)
    violated_thresholds: list[str] = Field(default_factory=list)
    assert_results: list[AssertResult] = Field(default_factory=list)
    error: str | None = None
    trials: list[EvalTrialResult] = Field(default_factory=list)
    pass_rate: float | None = None
    pass_rate_ci: list[float] | None = None  # 95% Wilson [low, high]; with >1 trial (#153)


class EvalResult(BaseModel):
    """Aggregated result for a full suite execution."""

    suite_name: str
    suite_path: str
    executed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    total: int
    passed: int
    failed: int
    no_baseline: int
    total_cost: float  # sum of the actual cost of every case run, judges included
    judge_cost: float = 0.0  # of which LLM judges (#147)
    cases: list[EvalCaseResult]
    # Repeated trials (#151)
    trials: int = 1
    min_pass_rate: float = 1.0
    total_trials: int = 0
    error_trials: int = 0
    reliability: list[dict[str, float]] = Field(default_factory=list)  # k, pass_at_k, pass_hat_k
    # Uncertainty (#153): 95% Wilson intervals. pass_rate_ci is over cases (a
    # case passes unless its verdict is fail); trials_* over all trials.
    pass_rate_ci: list[float] | None = None
    trials_passed: int = 0
    trials_pass_rate_ci: list[float] | None = None


__all__ = [
    "EvalThresholds",
    "threshold_violations",
    "EvalAssert",
    "EvalCase",
    "EvalSuite",
    "AssertResult",
    "EvalCaseResult",
    "EvalResult",
    "EvalTrialResult",
    "TrialOutcome",
]
