"""#157 through `binex run`: an empty model reply fails the node, its spend is
recorded, and dependents do not run on a null input."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli


def _empty_at_token_limit(**kwargs):
    return litellm.ModelResponse(
        model="gpt-4o-mini",
        choices=[{"index": 0, "message": {"role": "assistant", "content": None},
                  "finish_reason": "length"}],
        usage={"prompt_tokens": 20, "completion_tokens": 80, "total_tokens": 100},
    )


def test_binex_run_fails_an_empty_reply_and_records_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(store))
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: empty-reply\n"
        "nodes:\n"
        "  writer:\n"
        '    agent: "llm://gpt-4o-mini"\n'
        '    system_prompt: "Write one sentence."\n'
        "    outputs: [result]\n"
        "    config:\n"
        "      max_tokens: 80\n"
        "  reviewer:\n"
        '    agent: "local://echo"\n'
        "    outputs: [review]\n"
        "    depends_on: [writer]\n"
    )

    async def fake(**kwargs):
        return _empty_at_token_limit(**kwargs)

    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["run", str(wf)])

    assert result.exit_code != 0, result.output
    with sqlite3.connect(store / "binex.db") as con:
        (status,) = con.execute("SELECT status FROM runs").fetchone()
        records = dict(con.execute("SELECT task_id, status FROM execution_records"))
        (error,) = con.execute(
            "SELECT error FROM execution_records WHERE task_id = 'writer'").fetchone()
        costs = con.execute(
            "SELECT task_id, cost, completion_tokens FROM cost_records").fetchall()

    assert status == "failed"
    assert records["writer"] == "failed"
    assert records.get("reviewer") != "completed"
    assert "model returned no content (finish_reason: length" in error
    assert "raise max_tokens" in error
    assert [(t, tok) for t, _, tok in costs] == [("writer", 80)]
    assert costs[0][1] > 0  # the empty reply was billed and is recorded
