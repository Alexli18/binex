"""#153: Wilson intervals and the exact McNemar test, against known values."""

from __future__ import annotations

import pytest

from binex.eval.stats import compare_results, mcnemar_exact, wilson_interval


@pytest.mark.parametrize("passed, n, low, high", [
    (5, 10, 0.2366, 0.7634),
    (0, 10, 0.0, 0.2775),
    (10, 10, 0.7225, 1.0),
    (9, 12, 0.4677, 0.9111),
])
def test_wilson_known_values(passed: int, n: int, low: float, high: float) -> None:
    lo, hi = wilson_interval(passed, n)
    assert lo == pytest.approx(low, abs=1e-4)
    assert hi == pytest.approx(high, abs=1e-4)


def test_wilson_rejects_bad_counts() -> None:
    with pytest.raises(ValueError):
        wilson_interval(3, 2)
    with pytest.raises(ValueError):
        wilson_interval(0, 0)


@pytest.mark.parametrize("b, c, p", [
    (4, 1, 0.375),          # 2 * (C(5,0)+C(5,1)) / 2^5
    (1, 4, 0.375),          # symmetric
    (0, 0, 1.0),            # no discordant pairs
    (10, 0, 2 / 1024),
    (3, 3, 1.0),            # capped at 1
])
def test_mcnemar_exact(b: int, c: int, p: float) -> None:
    assert mcnemar_exact(b, c) == pytest.approx(p)


def _payload(suite: str, verdicts: dict[str, str]) -> dict:
    return {"suite_name": suite, "cases": [
        {"case_id": cid, "verdict": v} for cid, v in verdicts.items()
    ]}


def test_compare_results_pairs_by_case() -> None:
    a = _payload("s", {"c1": "pass", "c2": "pass", "c3": "fail", "c4": "no_baseline",
                       "only_a": "pass"})
    b = _payload("s", {"c1": "pass", "c2": "fail", "c3": "pass", "c4": "fail",
                       "only_b": "fail"})
    cmp = compare_results(a, b)

    assert cmp["paired"] == 4
    assert cmp["both_pass"] == 1 and cmp["both_fail"] == 0
    assert cmp["pass_to_fail"] == ["c2", "c4"]  # no_baseline counts as passing
    assert cmp["fail_to_pass"] == ["c3"]
    assert cmp["only_in_a"] == ["only_a"] and cmp["only_in_b"] == ["only_b"]
    assert cmp["p_value"] == pytest.approx(mcnemar_exact(2, 1))
    assert cmp["significant"] is False
    assert cmp["a"]["passed"] == 4 and cmp["a"]["total"] == 5
    assert cmp["a"]["pass_rate_ci"] == pytest.approx(list(wilson_interval(4, 5)))


def test_compare_results_refuses_different_suites() -> None:
    with pytest.raises(ValueError, match="different suites"):
        compare_results(_payload("s1", {"c": "pass"}), _payload("s2", {"c": "pass"}))
