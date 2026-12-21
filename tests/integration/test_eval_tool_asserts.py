"""#155 end to end: tool calls are recorded on the node's execution record, and
eval suites can assert on them (tool_called / tool_not_called) and on the
environment after the run (command).

The LLM is litellm's real response objects returned in a scripted order: first
a tool call, then the final answer. The tools themselves (builtin calculator)
really run.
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


def _tool_call_response(*calls: tuple[str, str]):
    return litellm.ModelResponse(model="gpt-4o-mini", choices=[{
        "index": 0, "finish_reason": "tool_calls",
        "message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{i}", "type": "function",
             "function": {"name": name, "arguments": args}}
            for i, (name, args) in enumerate(calls)
        ]},
    }], usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _answer(text: str):
    return litellm.ModelResponse(model="gpt-4o-mini", choices=[{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": text},
    }], usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _script(*responses):
    queue = list(responses)

    async def fake(**kwargs):
        return queue.pop(0)

    return fake


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(path))
    monkeypatch.chdir(tmp_path)  # workspaces live under ./.binex/workspaces
    return path


WORKFLOW = """\
name: tools
{workspace}nodes:
  math:
    agent: "llm://gpt-4o-mini"
    system_prompt: "Compute."
    outputs: [result]
    tools: ["builtin://calculator"]
"""


def _suite(tmp_path: Path, asserts: str, *, workspace: bool = False) -> Path:
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(
        workspace="workspace: {source: empty}\n" if workspace else "",
    ))
    suite = tmp_path / "suite.yaml"
    suite.write_text(f"name: tool-suite\nworkflow: {wf}\ncases:\n  - id: c\n    asserts:\n"
                     + textwrap.indent(textwrap.dedent(asserts), "      "))
    return suite


def _eval(suite: Path, *responses) -> dict:
    with patch("litellm.acompletion", _script(*responses)):
        result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return json.loads(result.stdout)["cases"][0]


def _statuses(case: dict) -> list[tuple[str, str]]:
    return [(a["status"], a["reason"]) for a in case["assert_results"]]


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def test_tool_calls_are_recorded_on_the_execution_record(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(workspace=""))
    responses = (
        _tool_call_response(("calculator", '{"expression": "2+3"}'),
                            ("no_such_tool", "{}"),
                            ("calculator", "not json")),
        _answer("The answer is 5."),
    )
    with patch("litellm.acompletion", _script(*responses)):
        result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exit_code == 0, result.output

    with sqlite3.connect(store / "binex.db") as con:
        (raw,) = con.execute(
            "SELECT tool_calls FROM execution_records WHERE task_id = 'math'").fetchone()
    calls = json.loads(raw)
    assert calls[0] == {"round": 1, "name": "calculator",
                        "arguments": {"expression": "2+3"}, "result": "5"}
    assert calls[1]["name"] == "no_such_tool" and calls[1]["error"] == "unknown tool"
    assert calls[2]["name"] == "calculator" and calls[2]["arguments"] is None
    assert calls[2]["error"].startswith("invalid JSON arguments")


def test_long_tool_results_are_truncated_in_the_record(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(workspace=""))
    responses = (
        _tool_call_response(("calculator", '{"expression": "10**3000"}')),
        _answer("big"),
    )
    with patch("litellm.acompletion", _script(*responses)):
        CliRunner().invoke(cli, ["run", str(wf)])
    with sqlite3.connect(store / "binex.db") as con:
        (raw,) = con.execute("SELECT tool_calls FROM execution_records").fetchone()
    [call] = json.loads(raw)
    assert len(call["result"]) == 2000 and call["result_truncated"] is True


# ---------------------------------------------------------------------------
# tool_called / tool_not_called
# ---------------------------------------------------------------------------

def test_tool_called_and_not_called(tmp_path: Path, store: Path) -> None:
    suite = _suite(tmp_path, """\
        - type: tool_called
          tool: calculator
          args: {expression: "2+3"}
          result_contains: "5"
        - type: tool_not_called
          tool: shell_command
        - type: tool_called
          tool: fetch_url
        - type: tool_not_called
          tool: calculator
        - type: tool_called
          tool: calculator
          args: {expression: "9*9"}
        - type: tool_called
          tool: calculator
          max_calls: 0
    """)
    case = _eval(suite,
                 _tool_call_response(("calculator", '{"expression": "2+3"}')),
                 _answer("5"))
    s = _statuses(case)
    assert s[0][0] == "passed"
    assert s[1][0] == "passed"
    assert s[2] == ("failed", "tool 'fetch_url' was called 0 time(s), expected at least 1")
    assert s[3][0] == "failed" and "was called 1 time(s)" in s[3][1]
    assert s[4][0] == "failed" and "with args {'expression': '9*9'}" in s[4][1]
    assert s[5][0] == "failed" and "at most 0" in s[5][1]
    assert case["verdict"] == "fail"


def test_tool_asserts_default_to_every_node(tmp_path: Path, store: Path) -> None:
    """Content asserts look at terminal nodes; tools are usually called earlier."""
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(workspace="") + (
        "  writer:\n"
        '    agent: "local://echo"\n'
        "    outputs: [final]\n"
        "    depends_on: [math]\n"
    ))
    suite = tmp_path / "suite.yaml"
    suite.write_text(f"name: s\nworkflow: {wf}\ncases:\n  - id: c\n    asserts:\n"
                     "      - {type: tool_called, tool: calculator}\n"
                     "      - {type: tool_called, tool: calculator, node: writer}\n")
    case = _eval(suite,
                 _tool_call_response(("calculator", '{"expression": "1+1"}')),
                 _answer("2"))
    assert [a["status"] for a in case["assert_results"]] == ["passed", "failed"]


@pytest.mark.parametrize("assert_yaml, message", [
    ("{type: tool_called}", "requires 'tool'"),
    ("{type: tool_called, tool: x, min_calls: -1}", "min_calls"),
    ("{type: tool_called, tool: x, min_calls: 3, max_calls: 1}", "max_calls"),
    ("{type: command}", "requires 'run'"),
    ("{type: contains, value: x, tool: calculator}", "only to"),
])
def test_invalid_tool_and_command_asserts(tmp_path: Path, assert_yaml: str, message) -> None:
    from binex.eval.loader import load_suite

    (tmp_path / "w.yaml").write_text(WORKFLOW.format(workspace=""))
    path = tmp_path / "suite.yaml"
    path.write_text(f"name: s\nworkflow: w.yaml\ncases:\n  - id: c\n    asserts:\n"
                    f"      - {assert_yaml}\n")
    with pytest.raises(ValueError, match=message):
        load_suite(path)


# ---------------------------------------------------------------------------
# command
# ---------------------------------------------------------------------------

def test_command_asserts(tmp_path: Path, store: Path) -> None:
    suite = _suite(tmp_path, """\
        - type: command
          run: 'test -f suite.yaml && echo "run=$BINEX_RUN_ID"'
          stdout_contains: "run=run_"
        - type: command
          run: "echo boom >&2; exit 3"
        - type: command
          run: "echo hello"
          stdout_contains: "goodbye"
        - type: command
          run: "sleep 5"
          timeout_s: 0.5
        - type: command
          run: 'test -z "$BINEX_WORKSPACE"'
    """)
    case = _eval(suite, _answer("done"))
    s = _statuses(case)
    assert s[0][0] == "passed"                       # cwd = suite dir, run id in env
    assert s[1][0] == "failed" and "exit code 3" in s[1][1] and "boom" in s[1][1]
    assert s[2][0] == "failed" and "'goodbye' not in stdout" in s[2][1]
    assert s[3][0] == "error" and "timed out after 0.5s" in s[3][1]
    assert s[4][0] == "passed"                       # no workspace: variable unset


def test_command_sees_the_run_workspace(tmp_path: Path, store: Path) -> None:
    suite = _suite(tmp_path, """\
        - type: command
          run: 'test -d "$BINEX_WORKSPACE" && test -d "$BINEX_WORKSPACE/.git"'
    """, workspace=True)
    case = _eval(suite, _answer("done"))
    assert case["assert_results"][0]["status"] == "passed", case["assert_results"]
