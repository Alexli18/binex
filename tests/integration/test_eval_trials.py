"""#151 end to end: `binex eval run --trials N` with a real SQLite store.

The judge (an llm_judge assert) is the only stub: litellm.acompletion returns a
scripted sequence of verdicts, so trials can be made to pass, fail or error.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import litellm
import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from binex.cli.main import cli
from binex.ui.server import create_app

_real = litellm.acompletion


def _verdicts(*replies: str):
    """A judge stub that answers the given JSON replies in order."""
    queue = list(replies)
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        content = queue.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return fake, calls


# The {"pass": bool} form works with and without the #154 "verdict" field.
PASS = '{"pass": true, "reason": "ok"}'
FAIL = '{"pass": false, "reason": "bad"}'
BROKEN = '{"pass": "maybe"}'  # non-boolean -> assert error


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(path))
    return path


def _suite(tmp_path: Path, node: str | None = None) -> Path:
    wf = tmp_path / "flow.yaml"
    wf.write_text(node or textwrap.dedent("""\
        name: trials
        nodes:
          worker:
            agent: "local://echo"
            outputs: [result]
        """))
    suite = tmp_path / "suite.yaml"
    suite.write_text(textwrap.dedent(f"""\
        name: trials-suite
        workflow: {wf}
        cases:
          - id: flaky
            asserts:
              - type: llm_judge
                node: worker
                prompt: "Good?"
                model: "stub/model"
        """))
    return suite


def _run(*args: str, judge) -> object:
    with patch("litellm.acompletion", judge):
        return CliRunner().invoke(cli, ["eval", "run", *args])


def test_trials_report_counts_rate_and_reliability(tmp_path: Path, store: Path) -> None:
    judge, calls = _verdicts(PASS, FAIL, PASS, BROKEN)
    result = _run(str(_suite(tmp_path)), "--trials", "4", "--json", judge=judge)

    assert result.exit_code == 1, result.output  # 2/4 < default min pass rate 1.0
    assert len(calls) == 4
    payload = json.loads(result.stdout)
    case = payload["cases"][0]
    assert case["verdict"] == "fail"
    assert [t["outcome"] for t in case["trials"]] == ["pass", "fail", "pass", "error"]
    assert [t["trial"] for t in case["trials"]] == [1, 2, 3, 4]
    assert len({t["run_id"] for t in case["trials"]}) == 4  # four separate runs
    assert case["pass_rate"] == pytest.approx(0.5)
    assert payload["trials"] == 4 and payload["min_pass_rate"] == 1.0
    assert payload["error_trials"] == 1 and payload["total_trials"] == 4
    rel = {r["k"]: r for r in payload["reliability"]}
    assert rel[1]["pass_at_k"] == pytest.approx(0.5)
    assert rel[4]["pass_at_k"] == pytest.approx(1.0)
    assert rel[4]["pass_hat_k"] == pytest.approx(0.0)


def test_min_pass_rate_relaxes_the_verdict(tmp_path: Path, store: Path) -> None:
    judge, _ = _verdicts(PASS, FAIL, PASS, PASS, PASS)
    result = _run(str(_suite(tmp_path)), "--trials", "5", "--min-pass-rate", "0.8", "--json",
                  judge=judge)
    assert result.exit_code == 0, result.output
    case = json.loads(result.stdout)["cases"][0]
    assert case["pass_rate"] == pytest.approx(0.8)
    assert case["verdict"] == "no_baseline"  # passed the rate; nothing blessed yet


def test_table_output(tmp_path: Path, store: Path) -> None:
    judge, _ = _verdicts(PASS, FAIL, PASS, BROKEN)
    result = _run(str(_suite(tmp_path)), "--trials", "4", judge=judge)
    out = result.output
    assert "2/1/1/0" in out          # pass/fail/error/unknown
    assert "0.50" in out             # pass rate
    assert "Reliability over 4 trials" in out
    assert "errors: 1 of 4 trials (counted as not passed)" in out


def test_single_trial_output_is_unchanged(tmp_path: Path, store: Path) -> None:
    judge, _ = _verdicts(PASS)
    result = _run(str(_suite(tmp_path)), "--json", judge=judge)
    payload = json.loads(result.stdout)
    assert payload["trials"] == 1 and payload["reliability"] == []
    case = payload["cases"][0]
    assert case["verdict"] == "no_baseline" and len(case["trials"]) == 1
    assert "Reliability" not in _run(str(_suite(tmp_path)), judge=_verdicts(PASS)[0]).output


@pytest.mark.parametrize("args, message", [
    (["--trials", "0"], "--trials"),
    (["--min-pass-rate", "1.5"], "--min-pass-rate"),
])
def test_invalid_options(tmp_path: Path, store: Path, args, message) -> None:
    result = CliRunner().invoke(cli, ["eval", "run", str(_suite(tmp_path)), *args])
    assert result.exit_code == 2 and message in result.output


def test_trials_do_not_reuse_the_node_cache(tmp_path: Path, store: Path) -> None:
    """A node with `cache: true` must run in every trial, or pass^k means nothing."""
    llm_calls: list[dict] = []
    judge_queue = [PASS, PASS, PASS]

    async def fake(**kwargs):
        if kwargs["model"] == "stub/model":
            message = SimpleNamespace(content=judge_queue.pop(0))
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])
        llm_calls.append(kwargs)
        return await _real(**kwargs, mock_response="an answer")

    node = textwrap.dedent("""\
        name: trials
        nodes:
          worker:
            agent: "llm://gpt-4o-mini"
            system_prompt: "Answer."
            outputs: [result]
            cache: true
        """)
    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(
            cli, ["eval", "run", str(_suite(tmp_path, node)), "--trials", "3", "--json"],
        )
    assert result.exit_code == 0, result.output
    assert len(llm_calls) == 3


def test_bless_takes_the_latest_passing_trial(tmp_path: Path, store: Path) -> None:
    suite = _suite(tmp_path)
    judge, _ = _verdicts(PASS, PASS, FAIL)
    payload = json.loads(_run(str(suite), "--trials", "3", "--json", judge=judge).stdout)
    trial_runs = [t["run_id"] for t in payload["cases"][0]["trials"]]

    result = CliRunner().invoke(cli, ["eval", "bless", str(suite)])

    assert result.exit_code == 0, result.output
    with sqlite3.connect(store / "binex.db") as con:
        (blessed,) = con.execute("SELECT run_id FROM eval_baselines").fetchone()
    assert blessed == trial_runs[1]  # trial 2: the latest that passed, not trial 3


def test_bless_refuses_when_the_latest_execution_has_no_passing_trial(
    tmp_path: Path, store: Path,
) -> None:
    suite = _suite(tmp_path)
    judge, _ = _verdicts(FAIL, BROKEN)
    _run(str(suite), "--trials", "2", "--json", judge=judge)

    result = CliRunner().invoke(cli, ["eval", "bless", str(suite)])

    assert "no passing run in the latest execution" in result.output
    with sqlite3.connect(store / "binex.db") as con:
        assert con.execute("SELECT count(*) FROM eval_baselines").fetchone() == (0,)


def test_bless_from_the_web_follows_the_rules_of_the_cli(tmp_path: Path, store: Path) -> None:
    """#179: a trial of this suite and case can be blessed, any other run cannot."""
    suite = _suite(tmp_path)
    judge, _ = _verdicts(PASS, FAIL)
    (case,) = json.loads(_run(str(suite), "--trials", "2", "--json", judge=judge).stdout)["cases"]
    first = case["trials"][0]["run_id"]
    client = TestClient(create_app())

    def bless(**changed: str) -> httpx.Response:
        body = {"suite": name, "case_id": case["case_id"], "run_id": first, **changed}
        return client.post("/api/v1/eval/baselines", json=body)

    def baselines() -> list[dict[str, str]]:
        return client.get("/api/v1/eval/baselines", params={"suite": name}).json()["baselines"]

    name = yaml.safe_load(suite.read_text())["name"]
    for changed in ({"run_id": "run_none"}, {"case_id": "other"}, {"suite": "other"}):
        refused = bless(**changed)
        assert refused.status_code == 422
        assert refused.json()["error_code"] == "bless_refused"
    assert baselines() == []

    assert bless().status_code == 200
    assert baselines() == [{"case_id": case["case_id"], "run_id": first}]

    # The next execution is compared with the run blessed in the browser.
    judge, _ = _verdicts(PASS)
    (again,) = json.loads(_run(str(suite), "--json", judge=judge).stdout)["cases"]
    assert again["baseline_run_id"] == first


def test_bless_refuses_a_foreign_run_unless_forced(tmp_path: Path, store: Path) -> None:
    suite = str(_suite(tmp_path))
    refused = CliRunner().invoke(cli, ["eval", "bless", suite, "--run", "run_none"])
    assert refused.exit_code == 2
    assert "Use --force to override" in refused.output
    forced = CliRunner().invoke(cli, ["eval", "bless", suite, "--run", "run_none", "--force"])
    assert forced.exit_code == 0, forced.output


def test_trial_columns_line_up_with_the_header(tmp_path: Path, store: Path) -> None:
    judge, _ = _verdicts(PASS, FAIL)
    lines = _run(str(_suite(tmp_path)), "--trials", "2", judge=judge).output.splitlines()
    header = next(line for line in lines if "Trials p/f/e/u" in line)
    row = next(line for line in lines if line.startswith("flaky"))
    assert row.index("1/1/0/0") == header.index("Trials p/f/e/u")
    assert row.index("0.50") == header.index("Rate")
    assert row.index("0.09–0.91") == header.index("95% CI")  # #153 Wilson column


def test_unknown_verdicts_get_their_own_bucket(tmp_path: Path, store: Path) -> None:
    """With #154 merged: a trial failed only by an undecided judge is 'unknown'."""
    unknown = '{"verdict": "unknown", "reason": "no question given"}'
    judge, _ = _verdicts(PASS, unknown, FAIL)
    result = _run(str(_suite(tmp_path)), "--trials", "3", "--json", judge=judge)

    case = json.loads(result.stdout)["cases"][0]
    assert [t["outcome"] for t in case["trials"]] == ["pass", "unknown", "fail"]
    assert case["pass_rate"] == pytest.approx(1 / 3)
    table = _run(str(_suite(tmp_path)), "--trials", "3",
                 judge=_verdicts(PASS, unknown, FAIL)[0]).output
    assert "1/1/0/1" in table
