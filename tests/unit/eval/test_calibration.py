"""#152: calibration set loading and the metrics computed from judge verdicts."""

from __future__ import annotations

from pathlib import Path

import pytest

from binex.eval.calibration import (
    CalibrationVerdict,
    compute_metrics,
    load_calibration_set,
)
from binex.eval.models import EvalAssert
from binex.eval.stats import wilson_interval
from binex.models.assertion import Assertion


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "cal.yaml"
    path.write_text(text)
    return path


NODE_JUDGE = """\
name: polite-judge
judge:
  judge: "The answer must be polite."
  judge_model: gpt-4o-mini
items:
  - {id: a1, output: "Thanks!", label: pass, split: dev}
  - {id: a2, output: "Go away.", label: fail, split: test}
  - {id: a3, output: {"msg": "hi"}, label: pass}
"""


def test_loads_a_node_judge_set(tmp_path: Path) -> None:
    cal = load_calibration_set(_write(tmp_path, NODE_JUDGE))
    assert cal.name == "polite-judge"
    assert isinstance(cal.judge, Assertion) and cal.judge.judge_model == "gpt-4o-mini"
    assert [i.split for i in cal.items] == ["dev", "test", "dev"]  # default dev
    assert cal.items[2].text == '{"msg": "hi"}'  # rendered like node assertions do
    assert [i.id for i in cal.select("dev")] == ["a1", "a3"]
    assert [i.id for i in cal.select("all")] == ["a1", "a2", "a3"]


def test_loads_a_suite_judge_set(tmp_path: Path) -> None:
    cal = load_calibration_set(_write(tmp_path, """\
name: s
judge: {type: llm_judge, prompt: "Cites a source?", model: gpt-4o-mini}
items:
  - {id: x, output: "see [1]", label: pass}
"""))
    assert isinstance(cal.judge, EvalAssert) and cal.judge.prompt == "Cites a source?"
    assert cal.model == "gpt-4o-mini"


@pytest.mark.parametrize("text, message", [
    ("name: s\njudge: {judge: r}\nitems: []\n", "at least one item"),
    ("name: s\njudge: {judge: r}\nitems:\n  - {id: a, output: x, label: maybe}\n", "label"),
    ("name: s\njudge: {judge: r}\nitems:\n  - {id: a, output: x, label: pass}\n"
     "  - {id: a, output: y, label: fail}\n", "duplicate item id"),
    ("name: s\njudge: {contains: x}\nitems:\n  - {id: a, output: x, label: pass}\n",
     "only a judge"),
    ("name: s\njudge: {type: contains, value: x}\nitems:\n  - {id: a, output: x, label: pass}\n",
     "llm_judge"),
])
def test_invalid_sets_are_rejected(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_calibration_set(_write(tmp_path, text))


def _v(item_id: str, label: str, status: str) -> CalibrationVerdict:
    return CalibrationVerdict(id=item_id, label=label, status=status, reason="r")


def test_metrics_from_known_counts() -> None:
    verdicts = (
        [_v(f"tp{i}", "pass", "passed") for i in range(8)]
        + [_v(f"fn{i}", "pass", "failed") for i in range(2)]
        + [_v(f"tn{i}", "fail", "failed") for i in range(6)]
        + [_v(f"fp{i}", "fail", "passed") for i in range(1)]
        + [_v("u1", "fail", "unknown"), _v("e1", "pass", "error")]
    )
    m = compute_metrics(verdicts)

    assert m["confusion"] == {"tp": 8, "fn": 2, "tn": 6, "fp": 1}
    assert m["tpr"] == pytest.approx(0.8)
    assert m["tpr_ci"] == pytest.approx(list(wilson_interval(8, 10)))
    assert m["tnr"] == pytest.approx(6 / 7)
    assert m["tnr_ci"] == pytest.approx(list(wilson_interval(6, 7)))
    assert m["agreement"] == pytest.approx(14 / 17)
    assert m["decided"] == 17 and m["total"] == 19
    assert m["coverage"] == pytest.approx(17 / 19)
    assert m["unknown"] == {"pass": 0, "fail": 1}
    assert m["error"] == {"pass": 1, "fail": 0}
    assert [d["id"] for d in m["disagreements"]] == ["fn0", "fn1", "fp0"]
    assert [d["id"] for d in m["undecided"]] == ["u1", "e1"]


def test_metrics_without_a_class_have_no_rate() -> None:
    m = compute_metrics([_v("a", "pass", "passed")])
    assert m["tpr"] == 1.0 and m["tnr"] is None and m["tnr_ci"] is None
