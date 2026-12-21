"""#144/#145 through the public CLI entry points with real stores.

`binex run` and `binex eval run` are invoked via click with BINEX_STORE_PATH in
tmp_path; only the network call (`litellm.acompletion`) is stubbed.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from binex.cli.main import cli


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(path))
    return path


def _record_errors(store: Path) -> dict[str, str]:
    dbs = list(store.rglob("*.db"))
    assert dbs, f"no sqlite db under {store}"
    con = sqlite3.connect(dbs[0])
    try:
        rows = con.execute(
            "SELECT task_id, error FROM execution_records WHERE error IS NOT NULL"
        ).fetchall()
    finally:
        con.close()
    return dict(rows)


def test_binex_run_judge_outage_is_assertion_error(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: judge-outage
        nodes:
          n1:
            agent: "local://echo"
            outputs: [result]
            assertions:
              - name: polite
                judge: "must be polite"
        """))

    with patch("litellm.acompletion", AsyncMock(side_effect=RuntimeError("503 upstream"))):
        result = CliRunner().invoke(cli, ["run", str(wf)])

    assert result.exit_code != 0, result.output
    errors = _record_errors(store)
    assert errors["n1"].startswith("assertion error: "), errors
    assert "judge rejected" not in errors["n1"]


def test_binex_eval_run_string_pass_is_error_not_pass(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: judged
        nodes:
          worker:
            agent: "local://echo"
            outputs: [result]
        """))
    suite = tmp_path / "suite.yaml"
    suite.write_text(textwrap.dedent(f"""\
        name: judge-suite
        workflow: {wf}
        cases:
          - id: string-pass
            asserts:
              - type: llm_judge
                node: worker
                prompt: "Is it good?"
                model: "stub/model"
        """))
    reply = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content='{"pass": "false", "reason": "bad"}'),
    )])

    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    case = payload["cases"][0]
    assert case["verdict"] == "fail"
    assert case["assert_results"][0]["status"] == "error"
    assert "non-boolean" in case["assert_results"][0]["reason"]


# ---------------------------------------------------------------------------
# #146: a PASS on output the judge only partly saw is an error, end to end.
# local://echo returns {"msg": "no input"} (20 chars as JSON); limit 5.
# ---------------------------------------------------------------------------

def test_binex_run_pass_on_truncated_output_is_assertion_error(
    tmp_path: Path, store: Path,
) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: judge-truncated
        nodes:
          n1:
            agent: "local://echo"
            outputs: [result]
            assertions:
              - name: polite
                judge: "must be polite"
                judge_max_chars: 5
        """))
    reply = {"choices": [{"message": {"content": "PASS: fine"}}]}

    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        result = CliRunner().invoke(cli, ["run", str(wf)])

    assert result.exit_code != 0, result.output
    error = _record_errors(store)["n1"]
    assert error.startswith("assertion error: "), error
    assert "truncated to 5 of" in error


def test_binex_eval_run_pass_on_truncated_output_is_error(
    tmp_path: Path, store: Path,
) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: judged
        nodes:
          worker:
            agent: "local://echo"
            outputs: [result]
        """))
    suite = tmp_path / "suite.yaml"
    suite.write_text(textwrap.dedent(f"""\
        name: judge-suite
        workflow: {wf}
        cases:
          - id: truncated
            asserts:
              - type: llm_judge
                node: worker
                prompt: "Is it good?"
                model: "stub/model"
                max_chars: 5
        """))
    reply = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content='{"pass": true, "reason": "fine"}'),
    )])

    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])

    assert result.exit_code == 1, result.output
    case = json.loads(result.stdout)["cases"][0]
    assert case["assert_results"][0]["status"] == "error"
    assert "truncated to 5 of" in case["assert_results"][0]["reason"]


def test_binex_eval_run_reports_unknown_apart(tmp_path: Path, store: Path) -> None:
    """#154 end to end: unknown fails the case, is its own status, and is counted."""
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: judged
        nodes:
          worker:
            agent: "local://echo"
            outputs: [result]
        """))
    suite = tmp_path / "suite.yaml"
    suite.write_text(textwrap.dedent(f"""\
        name: judge-suite
        workflow: {wf}
        cases:
          - id: undecided
            asserts:
              - type: llm_judge
                node: worker
                prompt: "Is the answer correct?"
                model: "stub/model"
        """))
    reply = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content='{"verdict": "unknown", "reason": "no question given"}'),
    )])

    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        as_json = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])
        as_table = CliRunner().invoke(cli, ["eval", "run", str(suite)])

    assert as_json.exit_code == 1, as_json.output
    case = json.loads(as_json.stdout)["cases"][0]
    assert case["verdict"] == "fail"
    assert case["assert_results"][0]["status"] == "unknown"
    assert case["assert_results"][0]["reason"] == "no question given"
    assert as_table.exit_code == 1
    assert "Asserts: 0 failed, 0 error, 1 unknown" in as_table.output
