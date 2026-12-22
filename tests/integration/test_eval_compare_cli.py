"""#153 end to end: Wilson intervals in `eval run`, `eval history`, and the
paired McNemar comparison in `eval compare`, with a real SQLite store.

The judge (llm_judge asserts) is the only stub: it answers per case, so whole
executions can be made to pass or fail case by case.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from binex.cli.main import cli

CASES = ["c1", "c2", "c3", "c4", "c5", "c6"]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(path))
    return path


@pytest.fixture
def suite(tmp_path: Path) -> Path:
    wf = tmp_path / "flow.yaml"
    wf.write_text("name: s\nnodes:\n  worker:\n    agent: \"local://echo\"\n"
                  "    outputs: [result]\n")
    cases = "".join(textwrap.dedent(f"""\
          - id: {cid}
            asserts:
              - type: llm_judge
                node: worker
                prompt: "case {cid}"
                model: "stub/model"
        """) for cid in CASES)
    path = tmp_path / "suite.yaml"
    path.write_text(f"name: stats-suite\nworkflow: {wf}\ncases:\n" + textwrap.indent(cases, ""))
    return path


def _judge(passing: set[str]):
    """Pass the cases in `passing`, fail the rest (the case id is in the prompt)."""
    async def fake(**kwargs):
        prompt = kwargs["messages"][1]["content"]
        cid = prompt.rsplit("case ", 1)[1].strip()
        verdict = "true" if cid in passing else "false"
        content = f'{{"pass": {verdict}, "reason": "{cid}"}}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
    return fake


def _run(suite: Path, passing: set[str], *extra: str):
    with patch("litellm.acompletion", _judge(passing)):
        return CliRunner().invoke(cli, ["eval", "run", str(suite), *extra])


def test_eval_run_reports_a_wilson_interval(store: Path, suite: Path) -> None:
    result = _run(suite, {"c1", "c2", "c3"}, "--json")
    payload = json.loads(result.stdout)
    assert payload["pass_rate_ci"] == pytest.approx([0.1876, 0.8124], abs=1e-4)  # 3/6
    table = _run(suite, {"c1", "c2", "c3"}).output
    assert "Pass rate: 50% (95% CI 19–81%)" in table


def test_trials_add_per_case_and_overall_intervals(store: Path, suite: Path) -> None:
    result = _run(suite, set(CASES), "--trials", "2", "--json")
    payload = json.loads(result.stdout)
    case = payload["cases"][0]
    assert case["pass_rate_ci"] == pytest.approx([0.3424, 1.0], abs=1e-4)  # 2/2
    assert payload["trials_passed"] == 12
    assert payload["trials_pass_rate_ci"] == pytest.approx([0.7575, 1.0], abs=1e-4)  # 12/12
    table = _run(suite, set(CASES), "--trials", "2").output
    assert "Trials overall: 12/12 passed (100%, 95% CI 76–100%)" in table
    assert "0.34–1.00" in table


def test_single_trial_has_no_per_case_interval(store: Path, suite: Path) -> None:
    case = json.loads(_run(suite, {"c1"}, "--json").stdout)["cases"][0]
    assert case["pass_rate_ci"] is None


def test_history_and_compare(store: Path, suite: Path) -> None:
    first = json.loads(_run(suite, {"c1", "c2", "c3", "c4", "c5"}, "--json").stdout)
    second = json.loads(_run(suite, {"c1", "c2", "c6"}, "--json").stdout)
    assert first and second

    history = CliRunner().invoke(cli, ["eval", "history", str(suite), "--json"])
    assert history.exit_code == 0, history.output
    rows = json.loads(history.stdout)
    assert [r["passed"] for r in rows] == [3, 5]  # newest first
    ids = [r["id"] for r in rows]

    by_alias = CliRunner().invoke(
        cli, ["eval", "compare", "--suite", str(suite), "previous", "latest", "--json"],
    )
    assert by_alias.exit_code == 0, by_alias.output
    cmp = json.loads(by_alias.stdout)
    assert (cmp["a"]["id"], cmp["b"]["id"]) == (ids[1], ids[0])
    assert cmp["pass_to_fail"] == ["c3", "c4", "c5"]
    assert cmp["fail_to_pass"] == ["c6"]
    assert cmp["p_value"] == pytest.approx(0.625)  # 2 * (1 + 4) / 16

    by_id = CliRunner().invoke(cli, ["eval", "compare", ids[1], ids[0]])
    assert by_id.exit_code == 0, by_id.output
    assert "pass → fail: 3  (c3, c4, c5)" in by_id.output
    assert "fail → pass: 1  (c6)" in by_id.output
    assert "McNemar exact p = 0.625 — not significant at 0.05" in by_id.output


@pytest.mark.parametrize("args, message", [
    (["latest", "previous"], "--suite"),          # aliases need the suite
    (["eval_nope", "eval_nope2"], "not found"),
])
def test_compare_errors(store: Path, suite: Path, args, message) -> None:
    result = CliRunner().invoke(cli, ["eval", "compare", *args])
    assert result.exit_code == 2
    assert message in result.output


def test_damaged_stored_result_is_reported_not_fatal(store: Path, suite: Path) -> None:
    """#177: one bad row must not take down history, compare or bless."""
    _run(suite, set(CASES))
    _run(suite, set(CASES))
    history = ["eval", "history", str(suite)]
    newest, oldest = json.loads(CliRunner().invoke(cli, [*history, "--json"]).stdout)
    db = sqlite3.connect(store / "binex.db")
    try:
        db.execute("UPDATE eval_results SET payload = '{broken' WHERE id = ?", (newest["id"],))
        db.commit()
    finally:
        db.close()

    listed = CliRunner().invoke(cli, history)
    assert listed.exit_code == 0, listed.output
    first, second = [ln for ln in listed.stdout.splitlines() if ln.startswith("eval_")]
    assert newest["id"] in first and "unreadable" in first
    assert oldest["id"] in second and "pass 6/6" in second
    as_json = json.loads(CliRunner().invoke(cli, [*history, "--json"]).stdout)
    assert [r["readable"] for r in as_json] == [False, True]
    assert as_json[0]["passed"] is None

    compared = CliRunner().invoke(cli, ["eval", "compare", oldest["id"], newest["id"]])
    assert compared.exit_code == 2
    assert f"'{newest['id']}' cannot be read" in compared.output

    blessed = CliRunner().invoke(cli, ["eval", "bless", str(suite)])
    assert blessed.exit_code == 0, blessed.output
    assert f"skipping eval execution '{newest['id']}'" in blessed.output
