"""#147 for the eval-suite llm_judge: spend recorded in the case's run,
counted against the workflow budget, reported in the eval result, and kept
out of the baseline cost comparison.

`binex eval run` through click with a real SQLite store; litellm.acompletion is
the real function with ``mock_response``.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from pathlib import Path
from unittest.mock import patch

import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.eval.compare import compare_case
from binex.eval.models import EvalCase, EvalThresholds
from binex.models.cost import CostRecord
from binex.models.execution import RunSummary
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore

_real = litellm.acompletion


def _judge_says(text: str):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return await _real(**kwargs, mock_response=text)

    return fake, calls


def _suite(tmp_path: Path, budget: str = "") -> Path:
    wf = tmp_path / "flow.yaml"
    wf.write_text("name: judged\n" + budget + textwrap.dedent("""\
        nodes:
          worker:
            agent: "local://echo"
            outputs: [result]
        """))
    suite = tmp_path / "suite.yaml"
    suite.write_text(textwrap.dedent(f"""\
        name: judge-cost-suite
        workflow: {wf}
        cases:
          - id: judged
            asserts:
              - type: llm_judge
                node: worker
                prompt: "Is it good?"
                model: gpt-4o-mini
        """))
    return suite


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(path))
    return path


def test_eval_run_reports_and_records_judge_spend(tmp_path: Path, store: Path) -> None:
    fake, calls = _judge_says('{"pass": true, "reason": "fine"}')
    try:
        runner = CliRunner(mix_stderr=False)
    except TypeError:  # click >= 8.2 separates stdout/stderr already
        runner = CliRunner()
    with patch("litellm.acompletion", fake):
        result = runner.invoke(cli, ["eval", "run", str(_suite(tmp_path)), "--json"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    # stdout only: litellm's own logger may warn on stderr (it does when a test
    # process switches event loops), which `result.output` would mix in.
    payload = json.loads(result.stdout)
    case = payload["cases"][0]
    assert case["judge_cost"] > 0
    assert payload["judge_cost"] == pytest.approx(case["judge_cost"])
    assert case["cost"] == pytest.approx(case["judge_cost"])  # local://echo is free

    with sqlite3.connect(store / "binex.db") as con:
        (total,) = con.execute("SELECT total_cost FROM runs WHERE run_id = ?",
                               (case["run_id"],)).fetchone()
        rows = con.execute(
            "SELECT task_id, source FROM cost_records WHERE run_id = ?",
            (case["run_id"],)).fetchall()
    assert total == pytest.approx(case["cost"])  # the run's own total includes it
    assert ("worker::judge", "judge") in rows


def test_eval_run_table_shows_judge_cost(tmp_path: Path, store: Path) -> None:
    fake, _ = _judge_says('{"pass": true, "reason": "fine"}')
    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["eval", "run", str(_suite(tmp_path))])
    assert result.exit_code == 0, result.output
    assert "Cost: $" in result.output and "(judge $" in result.output


def test_eval_run_stop_budget_skips_the_suite_judge(tmp_path: Path, store: Path) -> None:
    fake, calls = _judge_says('{"pass": true, "reason": "fine"}')
    suite = _suite(tmp_path, budget="budget:\n  max_cost: 0.000000001\n  policy: stop\n")
    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])

    assert calls == []
    assert result.exit_code == 1, result.output
    case = json.loads(result.stdout)["cases"][0]
    assert case["verdict"] == "fail"
    assert case["assert_results"][0]["status"] == "error"
    assert case["assert_results"][0]["reason"].startswith("judge skipped: would exceed budget")


@pytest.mark.asyncio
async def test_cost_delta_compares_workflow_cost_without_judges() -> None:
    """A baseline blessed before judges were costed must not show a regression."""
    es, ats = InMemoryExecutionStore(), InMemoryArtifactStore()
    for run_id, judge in (("base", 0.0), ("cur", 0.002)):
        await es.create_run(RunSummary(
            run_id=run_id, workflow_name="wf", status="completed", total_nodes=1,
            total_cost=0.01 + judge,
        ))
        await es.record_cost(CostRecord(id=f"{run_id}-n", run_id=run_id, task_id="worker",
                                        cost=0.01, source="llm_tokens"))
        if judge:
            await es.record_cost(CostRecord(id=f"{run_id}-j", run_id=run_id,
                                            task_id="worker::judge", cost=judge,
                                            source="judge"))

    result = await compare_case(
        EvalCase(id="c"), "cur", "base", EvalThresholds(max_cost_delta=0.001), es, ats,
    )

    assert result.cost_delta == pytest.approx(0.0)
    assert result.violated_thresholds == []


def test_eval_run_json_stays_clean_with_an_unpriced_judge_model(
    tmp_path: Path, store: Path,
) -> None:
    """Found in a live run: litellm prints "Provider List: ..." to stdout when a
    model is not in its price map, which broke `eval run --json` (and would
    break `binex mcp serve`, whose stdout is the JSON-RPC channel)."""
    import sys

    sys.modules["litellm"].suppress_debug_info = False  # as in a fresh process
    model = "openrouter/no-such-vendor/free-model:free"
    suite = _suite(tmp_path)
    suite.write_text(suite.read_text().replace("gpt-4o-mini", model))
    fake, calls = _judge_says('{"pass": true, "reason": "fine"}')
    try:
        runner = CliRunner(mix_stderr=False)
    except TypeError:  # click >= 8.2 separates stdout/stderr already
        runner = CliRunner()
    with patch("litellm.acompletion", fake):
        result = runner.invoke(cli, ["eval", "run", str(suite), "--json"])

    assert len(calls) == 1
    assert "Provider List" not in result.stdout
    case = json.loads(result.stdout)["cases"][0]  # parses: stdout is pure JSON
    assert case["assert_results"][0]["status"] == "passed"
