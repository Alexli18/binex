"""Assertion results are stored with the execution and shown (#181).

Real CLI, engine, judge, SQLite store and HTTP app. ``litellm.acompletion`` is
the real function with ``mock_response``, so the judge cost is litellm's own.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.ui.server import create_app

_real_acompletion = litellm.acompletion

FLOW = """\
name: judged
nodes:
  answer:
    agent: llm://gpt-4o-mini
    system_prompt: Answer
    outputs: [out]
    assertions:
%s
  last:
    agent: llm://gpt-4o-mini
    system_prompt: Finish
    depends_on: [answer]
    outputs: [out]
"""
JUDGE = "      - {name: tone, judge: must be polite, judge_model: gpt-4o-mini}"


class Model:
    """Answers nodes with ``answer`` and the judge with ``verdict``."""

    def __init__(self) -> None:
        self.answer: str | Exception = "a polite answer"
        self.verdict: str | Exception = "PASS: greets the reader"
        self.judge_calls = 0

    async def __call__(self, **kwargs: Any) -> Any:
        judging = "evaluation judge" in kwargs["messages"][0]["content"]
        self.judge_calls += judging
        reply = self.verdict if judging else self.answer
        if isinstance(reply, Exception):
            raise reply
        return await _real_acompletion(**kwargs, mock_response=reply)


@pytest.fixture
def model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Model:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    fake = Model()
    monkeypatch.setattr("litellm.acompletion", fake)
    return fake


def _binex(*args: str) -> Any:
    return CliRunner().invoke(cli, list(args))


def _run(path: Path, *asserts: str, flags: tuple[str, ...] = ()) -> str:
    path.write_text(FLOW % "\n".join(asserts))
    result = _binex("run", str(path), "--json", *flags)
    return str(json.loads(result.stdout)["run_id"])


def _debug(run_id: str) -> dict[str, dict[str, Any]]:
    async def get() -> httpx.Response:
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.get(f"/api/v1/runs/{run_id}/debug")

    response = asyncio.run(get())
    assert response.status_code == 200, response.text
    return {n["node_id"]: n for n in response.json()["nodes"]}


def test_passes_and_rejections_are_both_stored(tmp_path: Path, model: Model) -> None:
    run_id = _run(tmp_path / "f.yaml", JUDGE, "      - {contains: Sources}")

    node = _debug(run_id)["answer"]
    passed, failed = node["assertions"]
    assert (passed["status"], passed["detail"]) == ("passed", "greets the reader")
    assert (passed["name"], passed["rubric"]) == ("tone", "must be polite")
    assert passed["judge_model"] == "gpt-4o-mini" and passed["judge_asked"] is True
    assert passed["judge_cost"] > 0
    assert (failed["status"], failed["checks"]) == ("failed", ["contains 'Sources'"])
    assert failed["detail"] == "output does not contain 'Sources'"
    assert failed["judge_model"] is None

    text = _binex("debug", run_id).output
    assert "[passed] tone: judge: must be polite" in text
    assert "greets the reader" in text and "[failed] contains 'Sources'" in text
    data = json.loads(_binex("debug", run_id, "--json").stdout)
    [cli_node] = [n for n in data["nodes"] if n["node_id"] == "answer"]
    assert cli_node["assertions"] == node["assertions"]


@pytest.mark.parametrize(("verdict", "status", "reason"), [
    ("UNKNOWN: no greeting to judge", "unknown", "no greeting to judge"),
    (ValueError("model is down"), "error", "model is down"),
])
def test_unknown_and_error_are_stored_as_such(
    tmp_path: Path, model: Model, verdict: str | Exception, status: str, reason: str,
) -> None:
    model.verdict = verdict
    [result] = _debug(_run(tmp_path / "f.yaml", JUDGE))["answer"]["assertions"]
    assert result["status"] == status and reason in result["detail"]


def test_judge_costs_are_split_between_assertions(tmp_path: Path, model: Model) -> None:
    pricier = JUDGE.replace("gpt-4o-mini", "gpt-4o")
    run_id = _run(tmp_path / "f.yaml", JUDGE, pricier)
    cheap, dear = [a["judge_cost"] for a in _debug(run_id)["answer"]["assertions"]]
    assert 0 < cheap < dear
    with sqlite3.connect(tmp_path / ".binex" / "binex.db") as con:
        (total,) = con.execute(
            "SELECT SUM(cost) FROM cost_records WHERE source = 'judge'").fetchone()
    assert cheap + dear == pytest.approx(total)


def test_a_judge_that_was_not_asked_is_marked(tmp_path: Path, model: Model) -> None:
    both = JUDGE.replace("{name: tone", "{name: tone, contains: Sources")
    [result] = _debug(_run(tmp_path / "f.yaml", both))["answer"]["assertions"]
    assert model.judge_calls == 0
    assert result["judge_asked"] is False and result["judge_cost"] is None


def test_no_assertions_failed_before_and_not_recorded_differ(
    tmp_path: Path, model: Model,
) -> None:
    run_id = _run(tmp_path / "f.yaml", JUDGE)
    without = _debug(run_id)["last"]
    assert (without["assertions_declared"], without["assertions"]) == (False, None)

    with sqlite3.connect(tmp_path / ".binex" / "binex.db") as con:  # as an older version left it
        con.execute("UPDATE execution_records SET assertions = NULL")
    old = _debug(run_id)["answer"]
    assert (old["assertions_declared"], old["assertions"]) == (True, None)
    assert "not recorded for this run" in _binex("debug", run_id).output

    model.answer = ValueError("model is down")
    before = _debug(_run(tmp_path / "f.yaml", JUDGE))["answer"]
    assert (before["status"], before["assertions"]) == ("failed", [])


def test_reused_nodes_keep_the_results_of_the_run_that_checked_them(
    tmp_path: Path, model: Model,
) -> None:
    path = tmp_path / "f.yaml"
    original = _run(path, JUDGE, flags=("--cache",))
    cached = _run(path, JUDGE, flags=("--cache",))
    replayed = original
    for _ in range(2):  # a replay of a replay still names the original run
        out = _binex("replay", replayed, "--from", "last", "--workflow", str(path), "--json")
        assert out.exit_code == 0, out.output
        replayed = json.loads(out.stdout)["run_id"]

    assert model.judge_calls == 1  # reuse costs nothing
    [first] = _debug(original)["answer"]["assertions"]
    assert first["reused_from"] is None
    for run_id in (cached, replayed):
        [result] = _debug(run_id)["answer"]["assertions"]
        assert result == {**first, "reused_from": original}


def test_a_pattern_is_checked_on_its_last_step(tmp_path: Path, model: Model) -> None:
    """#197: these assertions used to be dropped, and the run passed."""
    model.verdict = "FAIL: rude"
    path = tmp_path / "p.yaml"
    path.write_text(
        "name: p\nnodes:\n  review:\n    pattern: critic\n    agent: llm://gpt-4o-mini\n"
        f"    outputs: [out]\n    assertions:\n{JUDGE}\n",
    )
    result = _binex("run", str(path), "--json")
    assert result.exit_code != 0
    nodes = _debug(json.loads(result.stdout)["run_id"])
    assert model.judge_calls == 1
    assert nodes["review.draft"]["assertions_declared"] is False
    last = nodes["review.refine"]
    assert (last["status"], last["assertions"][0]["status"]) == ("failed", "failed")
