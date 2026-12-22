"""Uncertainty for eval results (#153).

- :func:`wilson_interval` — 95% Wilson score interval for a pass rate. Unlike
  the normal approximation it stays inside [0, 1] and behaves on small n,
  which is the usual size of an eval suite.
- :func:`mcnemar_exact` — exact (binomial) McNemar test for two executions
  scored pass/fail on the same cases: only the discordant cases carry
  information, and under "no difference" each is equally likely either way.
- :func:`compare_results` — pairs two stored suite executions by case id.

A case counts as passing unless its verdict is ``fail`` (``no_baseline``
passes, as it does for the exit code).
"""

from __future__ import annotations

from math import comb, sqrt
from typing import Any

Z_95 = 1.959963984540054
ALPHA = 0.05


class SuiteMismatchError(ValueError):
    """The two executions belong to different suites."""


def wilson_interval(passed: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval for ``passed`` successes out of ``n``."""
    if n < 1 or not 0 <= passed <= n:
        raise ValueError(f"need n >= 1 and 0 <= passed <= n (passed={passed}, n={n})")
    p = passed / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for b and c discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    tail: float = sum(comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n
    return float(min(1.0, 2 * tail))


def case_passed(case: dict[str, Any]) -> bool:
    return case.get("verdict") != "fail"


def _side(record: dict[str, Any]) -> dict[str, Any]:
    cases = record.get("cases", [])
    passed = sum(case_passed(c) for c in cases)
    return {
        "id": record.get("id"),
        "executed_at": record.get("executed_at"),
        "passed": passed,
        "total": len(cases),
        "pass_rate_ci": list(wilson_interval(passed, len(cases))) if cases else None,
    }


def compare_results(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Paired comparison of two executions (EvalResult payloads) of one suite.

    ``pass_to_fail`` lists cases that passed in ``a`` and failed in ``b``.
    """
    if a.get("suite_name") != b.get("suite_name"):
        raise SuiteMismatchError(
            f"cannot compare different suites: {a.get('suite_name')!r} vs "
            f"{b.get('suite_name')!r}"
        )
    a_cases = {c["case_id"]: case_passed(c) for c in a.get("cases", [])}
    b_cases = {c["case_id"]: case_passed(c) for c in b.get("cases", [])}
    shared = [cid for cid in a_cases if cid in b_cases]
    pass_to_fail = [cid for cid in shared if a_cases[cid] and not b_cases[cid]]
    fail_to_pass = [cid for cid in shared if not a_cases[cid] and b_cases[cid]]
    p_value = mcnemar_exact(len(pass_to_fail), len(fail_to_pass))
    return {
        "suite_name": a.get("suite_name"),
        "a": _side(a),
        "b": _side(b),
        "paired": len(shared),
        "both_pass": sum(1 for cid in shared if a_cases[cid] and b_cases[cid]),
        "both_fail": sum(1 for cid in shared if not a_cases[cid] and not b_cases[cid]),
        "pass_to_fail": pass_to_fail,
        "fail_to_pass": fail_to_pass,
        "only_in_a": [cid for cid in a_cases if cid not in b_cases],
        "only_in_b": [cid for cid in b_cases if cid not in a_cases],
        "p_value": p_value,
        "alpha": ALPHA,
        "significant": p_value < ALPHA,
    }


__all__ = [
    "ALPHA",
    "SuiteMismatchError",
    "Z_95",
    "case_passed",
    "compare_results",
    "mcnemar_exact",
    "wilson_interval",
]
