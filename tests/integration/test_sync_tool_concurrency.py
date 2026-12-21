"""#166 through `binex run`: a slow sync python:// tool in one node no longer
stops an independent node from running meanwhile."""

from __future__ import annotations

import asyncio
import sqlite3
import textwrap
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli


def _call(name: str):
    return litellm.ModelResponse(model="gpt-4o-mini", choices=[{
        "index": 0, "finish_reason": "tool_calls",
        "message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}},
        ]},
    }], usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})


def _answer():
    return litellm.ModelResponse(model="gpt-4o-mini", choices=[{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "ok"},
    }], usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})


def test_independent_node_finishes_while_a_sync_tool_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "slowtools.py").write_text(textwrap.dedent("""\
        import time

        def slow_report() -> str:
            \"\"\"Take a while.\"\"\"
            time.sleep(1.5)
            return "report"
        """))
    wf = tmp_path / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: concurrent
        nodes:
          slow:
            agent: "llm://gpt-4o-mini"
            system_prompt: "Write the report."
            outputs: [result]
            tools: ["python://slowtools.slow_report"]
          fast:
            agent: "llm://gpt-4o-mini"
            system_prompt: "Quick answer."
            outputs: [result]
        """))
    queue = [_call("slow_report"), _answer()]

    async def fake(**kwargs):
        if kwargs["messages"][0]["content"].startswith("Quick"):
            # A reply that arrives 0.3 s later: with a blocked loop it cannot
            # be processed until the sync tool returns.
            await asyncio.sleep(0.3)
            return _answer()
        return queue.pop(0)

    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exit_code == 0, result.output

    with sqlite3.connect(tmp_path / "store" / "binex.db") as con:
        done = {t: datetime.fromisoformat(ts) for t, ts in con.execute(
            "SELECT task_id, timestamp FROM execution_records")}
    # `fast` completes while `slow`'s tool is still sleeping, not after it.
    assert (done["slow"] - done["fast"]).total_seconds() > 1.0


def test_binex_run_finds_a_python_tool_next_to_the_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#168: python:// modules resolve relative to the workflow file, whatever
    the working directory (it used to work only under `eval run`)."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "localtools168.py").write_text(
        'def hello() -> str:\n    """Say hi."""\n    return "hi from localtools168"\n'
    )
    wf = project / "flow.yaml"
    wf.write_text(textwrap.dedent("""\
        name: local-tool
        nodes:
          n:
            agent: "llm://gpt-4o-mini"
            system_prompt: "Greet."
            outputs: [result]
            tools: ["python://localtools168.hello"]
        """))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    queue = [_call("hello"), _answer()]

    async def fake(**kwargs):
        return queue.pop(0)

    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exit_code == 0, result.output
    with sqlite3.connect(tmp_path / "store" / "binex.db") as con:
        (calls,) = con.execute("SELECT tool_calls FROM execution_records").fetchone()
    assert "hi from localtools168" in calls
