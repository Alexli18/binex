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
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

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


def _binex(*args: str, script: tuple = ()) -> dict:
    with patch("litellm.acompletion", _script(*script)):
        result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return json.loads(result.stdout)


def _eval(suite: Path, *responses) -> dict:
    return _binex("eval", "run", str(suite), script=responses)["cases"][0]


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
# Reused nodes and failed nodes (#223)
# ---------------------------------------------------------------------------

CALL = _tool_call_response(("calculator", '{"expression": "2+3"}'))
RECORDED = {"round": 1, "name": "calculator", "arguments": {"expression": "2+3"}, "result": "5"}
LAST_NODE = """\
  last:
    agent: "llm://gpt-4o-mini"
    system_prompt: "Finish."
    outputs: [final]
    depends_on: [math]
"""


def _calls(store: Path, run_id: str, node: str = "math") -> list:
    """tool_calls of every execution of *node* in the run, oldest first."""
    with sqlite3.connect(store / "binex.db") as con:
        rows = con.execute(
            "SELECT tool_calls FROM execution_records WHERE run_id = ? AND task_id = ?"
            " ORDER BY rowid", (run_id, node)).fetchall()
    return [json.loads(raw) if raw else None for (raw,) in rows]


def test_tool_asserts_give_the_same_result_on_a_cached_run(
    tmp_path: Path, store: Path,
) -> None:
    suite = _suite(tmp_path, """\
        - {type: tool_called, tool: calculator, args: {expression: "2+3"}}
        - {type: tool_not_called, tool: calculator}
    """)
    wf = tmp_path / "flow.yaml"
    wf.write_text(wf.read_text() + "    cache: true\n")
    first = _eval(suite, CALL, _answer("5"))
    assert [s for s, _ in _statuses(first)] == ["passed", "failed"]
    for _ in range(2):  # no scripted reply left: the model is not asked again
        cached = _eval(suite)
        assert _statuses(cached) == _statuses(first)
        assert _calls(store, cached["run_id"]) == [
            [{**RECORDED, "reused_from": first["run_id"]}]]
    assert _calls(store, first["run_id"]) == [[RECORDED]]  # the source is untouched


def test_replay_keeps_tool_calls_through_a_chain_of_reuse(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(workspace="") + LAST_NODE)
    original = _binex("run", str(wf), "--cache", script=(CALL, _answer("5"), _answer("end")))
    # original -> cache hit -> replay -> replay of the replay
    run_id = _binex("run", str(wf), "--cache")["run_id"]
    for _ in range(2):
        run_id = _binex("replay", run_id, "--from", "last", "--workflow", str(wf),
                        script=(_answer("end"),))["run_id"]
        assert _calls(store, run_id) == [[{**RECORDED, "reused_from": original["run_id"]}]]
        assert _calls(store, run_id, "last") == [None]
    assert _calls(store, original["run_id"]) == [[RECORDED]]

    with sqlite3.connect(store / "binex.db") as con:  # as an older version left it
        con.execute("UPDATE execution_records SET tool_calls = NULL")
    old = _binex("replay", original["run_id"], "--from", "last", "--workflow", str(wf),
                 script=(_answer("end"),))
    assert _calls(store, old["run_id"]) == [None]


def test_resume_keeps_tool_calls_through_a_chain_of_reuse(tmp_path: Path, store: Path) -> None:
    wf = tmp_path / "flow.yaml"
    wf.write_text(WORKFLOW.format(workspace="") + LAST_NODE)
    # An empty reply fails `last`, so every run can be resumed again
    original = _binex("run", str(wf), script=(CALL, _answer("5"), _answer("")))["run_id"]
    run_id = original
    for reply in ("", "end"):
        run_id = _binex("resume", run_id, script=(_answer(reply),))["run_id"]
        assert _calls(store, run_id) == [[{**RECORDED, "reused_from": original}]]
    assert _calls(store, original) == [[RECORDED]]


def test_a_cached_loop_keeps_the_calls_of_each_round(tmp_path: Path, store: Path) -> None:
    """Rounds are several executions of one node; each has its own calls."""
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: loop\nnodes:\n  p:\n    pattern: reflexion\n    agent: llm://gpt-4o-mini\n"
        '    tools: ["builtin://calculator"]\n    outputs: [out]\n'
    )
    script = (
        CALL, _answer("draft 1"), _answer("be shorter"),  # only the actor calls the tool
        _answer("draft 2"), CALL, _answer("DONE"),        # only the reflector does
    )
    first = _binex("run", str(wf), "--cache", script=script)["run_id"]
    assert _calls(store, first, "p.actor") == [[RECORDED], None]
    assert _calls(store, first, "p.reflector") == [None, [RECORDED]]
    second = _binex("run", str(wf), "--cache")["run_id"]
    reused = [{**RECORDED, "reused_from": first}]
    assert _calls(store, second, "p.actor") == [reused, None]
    assert _calls(store, second, "p.reflector") == [None, reused]


@pytest.mark.parametrize("ending, error", [
    (CALL, "Exceeded max tool rounds (1)"),
    (_answer(""), "model returned no content"),
    (ValueError("provider is down"), "provider is down"),
])
def test_a_node_that_fails_in_the_adapter_keeps_its_tool_calls(
    tmp_path: Path, store: Path, ending, error: str,
) -> None:
    suite = _suite(tmp_path, "- {type: tool_not_called, tool: calculator}\n")
    wf = tmp_path / "flow.yaml"
    wf.write_text(wf.read_text() + "    config: {max_tool_rounds: 1}\n")
    case = _eval(suite, CALL, ending)
    assert _statuses(case) == [("failed", "tool 'calculator' was called 1 time(s)")]
    assert _calls(store, case["run_id"]) == [[RECORDED]]
    with sqlite3.connect(store / "binex.db") as con:
        [(message,)] = con.execute("SELECT error FROM execution_records").fetchall()
        [(cost,)] = con.execute("SELECT cost FROM cost_records").fetchall()
    assert error in message
    assert cost > 0  # the replies before the failure were billed


BOTH_ASSERTS = """\
    - {type: tool_not_called, tool: calculator}
    - {type: tool_called, tool: calculator}
"""
DISCARDED = {**RECORDED, "discarded_attempt": 1}


@pytest.mark.parametrize("ending", [ValueError("provider is down"), _answer("not json")])
def test_calls_of_a_discarded_attempt(tmp_path: Path, store: Path, ending) -> None:
    """#224: the tool did run, but the output does not come from that attempt."""
    suite = _suite(tmp_path, BOTH_ASSERTS)
    wf = tmp_path / "flow.yaml"
    wf.write_text(wf.read_text() + (
        "    output_schema: {type: object}\n"
        "    retry_policy: {max_retries: 2, backoff: fixed}\n"
        "    cache: true\n"
    ))
    first = _eval(suite, CALL, ending, _answer("{}"))
    assert _statuses(first) == [
        ("failed", "tool 'calculator' was called 1 time(s)"),
        ("failed", "tool 'calculator' was called 0 time(s) "
                   "(not counting 1 in discarded attempts), expected at least 1"),
    ]
    assert _calls(store, first["run_id"]) == [[DISCARDED]]
    cached = _eval(suite)
    assert _statuses(cached) == _statuses(first)
    assert _calls(store, cached["run_id"]) == [[{**DISCARDED, "reused_from": first["run_id"]}]]


def test_calls_of_both_attempts_are_kept_apart(tmp_path: Path, store: Path) -> None:
    suite = _suite(tmp_path, "- {type: tool_called, tool: calculator, max_calls: 1}\n")
    wf = tmp_path / "flow.yaml"
    wf.write_text(wf.read_text() + "    retry_policy: {max_retries: 2, backoff: fixed}\n")
    case = _eval(suite, CALL, ValueError("provider is down"), CALL, _answer("5"))
    assert _statuses(case) == [("passed", "")]
    assert _calls(store, case["run_id"]) == [[DISCARDED, RECORDED]]


@pytest.mark.parametrize("node_fields, reply, error", [
    ("output_schema: {type: object}", _answer("not json"), "Output schema validation failed"),
    ("budget: {max_cost: 0.0000001}", _answer("5"), "exceeded budget"),
])
def test_a_node_failed_by_the_runtime_keeps_its_calls(
    tmp_path: Path, store: Path, node_fields: str, reply, error: str,
) -> None:
    suite = _suite(tmp_path, BOTH_ASSERTS)
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        wf.read_text().replace("nodes:", "budget: {max_cost: 1, policy: stop}\nnodes:")
        + f"    {node_fields}\n"
    )
    case = _eval(suite, CALL, reply)
    assert [s for s, _ in _statuses(case)] == ["failed", "passed"]
    assert _calls(store, case["run_id"]) == [[RECORDED]]
    with sqlite3.connect(store / "binex.db") as con:
        [(message,)] = con.execute("SELECT error FROM execution_records").fetchall()
    assert error in message


@pytest.mark.parametrize("limit", ["deadline_ms: 300", "heartbeat_timeout_ms: 300"])
def test_a_tool_stopped_by_a_limit_was_called(
    tmp_path: Path, store: Path, limit: str,
) -> None:
    (tmp_path / "slow_tools_224.py").write_text(
        "import asyncio\n\nasync def wait_long() -> str:\n    await asyncio.sleep(60)\n"
    )
    suite = _suite(tmp_path, "- {type: tool_not_called, tool: wait_long}\n")
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        wf.read_text().replace("builtin://calculator", "python://slow_tools_224.wait_long")
        + f"    {limit}\n"
    )
    case = _eval(suite, _tool_call_response(("wait_long", "{}")))
    assert _statuses(case) == [("failed", "tool 'wait_long' was called 1 time(s)")]
    assert _calls(store, case["run_id"]) == [[{
        "round": 1, "name": "wait_long", "arguments": {}, "result": "",
        "error": "stopped before it finished",
    }]]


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
