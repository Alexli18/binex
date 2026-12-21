"""#151: unbiased pass@k and pass^k estimators over n trials with c passes."""

from __future__ import annotations

from math import comb

import pytest

from binex.eval.reliability import pass_at_k, pass_hat_k, reliability_table


@pytest.mark.parametrize("n, c, k", [(5, 3, 1), (5, 3, 2), (5, 3, 5), (10, 0, 3), (4, 4, 4)])
def test_estimators_match_their_definitions(n: int, c: int, k: int) -> None:
    assert pass_at_k(n, c, k) == pytest.approx(1 - comb(n - c, k) / comb(n, k))
    assert pass_hat_k(n, c, k) == pytest.approx(comb(c, k) / comb(n, k))


def test_k1_is_the_pass_rate() -> None:
    assert pass_at_k(5, 3, 1) == pytest.approx(0.6)
    assert pass_hat_k(5, 3, 1) == pytest.approx(0.6)


def test_k_equal_n_is_any_and_all() -> None:
    assert pass_at_k(5, 1, 5) == 1.0   # at least one passed
    assert pass_hat_k(5, 4, 5) == 0.0  # not all passed
    assert pass_hat_k(5, 5, 5) == 1.0


def test_pass_at_k_is_one_when_failures_cannot_fill_k() -> None:
    assert pass_at_k(5, 3, 3) == 1.0  # only 2 failures: any 3 include a pass


@pytest.mark.parametrize("bad", [(3, 4, 1), (3, 1, 0), (3, 1, 4), (0, 0, 1)])
def test_invalid_arguments(bad) -> None:
    with pytest.raises(ValueError):
        pass_at_k(*bad)


def test_reliability_table_averages_cases() -> None:
    # Two cases, 4 trials each: 4/4 and 2/4 passed.
    rows = reliability_table([(4, 4), (4, 2)], trials=4)
    assert [r["k"] for r in rows] == [1, 2, 3, 4]
    k1 = rows[0]
    assert k1["pass_at_k"] == pytest.approx((1.0 + 0.5) / 2)
    assert k1["pass_hat_k"] == pytest.approx((1.0 + 0.5) / 2)
    k4 = rows[-1]
    assert k4["pass_at_k"] == pytest.approx(1.0)
    assert k4["pass_hat_k"] == pytest.approx(0.5)
