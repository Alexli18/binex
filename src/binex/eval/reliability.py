"""Reliability over repeated trials (#151): unbiased pass@k and pass^k.

For a case run ``n`` times with ``c`` passes:

- ``pass@k`` — the chance that at least one of ``k`` trials drawn without
  replacement passes: ``1 - C(n-c, k) / C(n, k)`` (Chen et al., 2021).
- ``pass^k`` — the chance that all ``k`` pass: ``C(c, k) / C(n, k)``
  (the τ-bench reliability measure).

``k = 1`` is the plain pass rate for both. A suite's value is the mean over its
cases. Errored trials count as not passed; callers report them separately.
"""

from __future__ import annotations

from math import comb


def _check(n: int, c: int, k: int) -> None:
    if n < 1 or not 0 <= c <= n or not 1 <= k <= n:
        raise ValueError(f"need 1 <= k <= n and 0 <= c <= n (n={n}, c={c}, k={k})")


def pass_at_k(n: int, c: int, k: int) -> float:
    """Probability that at least one of k trials (of n, c passed) passes."""
    _check(n, c, k)
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Probability that all k trials (of n, c passed) pass."""
    _check(n, c, k)
    return comb(c, k) / comb(n, k)


def reliability_table(cases: list[tuple[int, int]], trials: int) -> list[dict[str, float]]:
    """Mean pass@k / pass^k over cases for k = 1..trials.

    ``cases`` holds ``(n, c)`` per case: trials run and trials passed.
    """
    if not cases:
        return []
    rows: list[dict[str, float]] = []
    for k in range(1, trials + 1):
        rows.append({
            "k": k,
            "pass_at_k": sum(pass_at_k(n, c, k) for n, c in cases) / len(cases),
            "pass_hat_k": sum(pass_hat_k(n, c, k) for n, c in cases) / len(cases),
        })
    return rows


__all__ = ["pass_at_k", "pass_hat_k", "reliability_table"]
