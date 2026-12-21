"""#147: the semantic diff/bisect judge reports what it actually spent.

The judge is real; litellm.acompletion is the real function with
``mock_response``, so tokens and cost are litellm's own.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import litellm
import pytest
from click.testing import CliRunner

from binex.trace.semantic_judge import (
    SemanticSpend,
    make_semantic_judge,
    semantic_spend_json,
)

_real = litellm.acompletion
REPLY = json.dumps({
    "structure": {"changed": False, "confidence": "high", "reason": "same"},
    "facts": {"changed": False, "confidence": "high", "reason": "same"},
    "tone_format": {"changed": True, "confidence": "high", "reason": "reworded"},
})


def _fake(reply: str = REPLY, *, fail: bool = False):
    async def fake(**kwargs):
        if fail:
            raise RuntimeError("503 upstream")
        return await _real(**kwargs, mock_response=reply)
    return fake


def _separated_runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:  # click >= 8.2 separates stdout/stderr already
        return CliRunner()


# ---------------------------------------------------------------------------
# The judge object
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_spend_accumulates_over_calls() -> None:
    judge = make_semantic_judge("gpt-4o-mini")
    with patch("litellm.acompletion", _fake()):
        first = await judge("a", "b")
        await judge("c", "d")

    assert first["tone_format"]["changed"] is True  # still returns the answers
    spend = judge.spend
    assert spend.calls == 2
    assert spend.prompt_tokens > 0 and spend.completion_tokens > 0
    assert spend.cost is not None and spend.cost > 0
    assert semantic_spend_json(judge) == {
        "calls": 2,
        "prompt_tokens": spend.prompt_tokens,
        "completion_tokens": spend.completion_tokens,
        "total_tokens": spend.prompt_tokens + spend.completion_tokens,
        "cost": spend.cost,
        "model": "gpt-4o-mini",
    }


@pytest.mark.asyncio
async def test_unparseable_reply_still_counts_its_spend() -> None:
    judge = make_semantic_judge("gpt-4o-mini")
    with patch("litellm.acompletion", _fake("not json at all")):
        assert await judge("a", "b") == {}
    assert judge.spend.calls == 1 and (judge.spend.cost or 0) > 0


@pytest.mark.asyncio
async def test_failed_call_is_not_counted() -> None:
    judge = make_semantic_judge("gpt-4o-mini")
    with patch("litellm.acompletion", _fake(fail=True)):
        assert await judge("a", "b") == {}
    assert judge.spend.calls == 0 and judge.spend.cost == 0.0


@pytest.mark.asyncio
async def test_unpriced_model_reports_unknown_cost() -> None:
    model = "openai/no-such-model-x"
    judge = make_semantic_judge(model)
    with patch("litellm.acompletion", _fake()):
        await judge("a", "b")
    assert judge.spend.calls == 1
    assert judge.spend.cost is None  # unknown, never shown as free
    assert judge.spend.prompt_tokens > 0


def test_a_plain_function_judge_has_no_spend() -> None:
    async def stub(a: str, b: str) -> dict:
        return {}
    assert semantic_spend_json(stub) is None


def test_format_line() -> None:
    spend = SemanticSpend(model="m", calls=2, prompt_tokens=10, completion_tokens=5,
                          cost=0.000123)
    assert spend.describe() == "2 judge call(s) on 'm', 15 tokens, actual cost $0.000123"
    unpriced = SemanticSpend(model="m", calls=1, prompt_tokens=3, completion_tokens=2,
                             cost=None)
    assert "actual cost unknown (unpriced model)" in unpriced.describe()


# ---------------------------------------------------------------------------
# `binex diff --semantic`
# ---------------------------------------------------------------------------

def _diff_result() -> dict:
    from tests.unit.trace.test_semantic_diff import _full_diff
    return _full_diff()


def test_cli_diff_json_includes_actual_spend(monkeypatch) -> None:
    from binex.cli.diff import diff_cmd

    async def fake_run_diff(a: str, b: str) -> dict:
        return _diff_result()

    monkeypatch.setattr("binex.cli.diff._run_diff", fake_run_diff)
    runner = _separated_runner()
    with patch("litellm.acompletion", _fake()):
        result = runner.invoke(diff_cmd, ["run_a", "run_b", "--semantic", "--yes", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)  # stdout stays clean JSON
    assert data["semantic_spend"]["calls"] == 1
    assert data["semantic_spend"]["cost"] > 0
    assert "actual cost $" in result.stderr


def test_cli_diff_text_prints_actual_spend(monkeypatch) -> None:
    from binex.cli.diff import diff_cmd

    async def fake_run_diff(a: str, b: str) -> dict:
        return _diff_result()

    monkeypatch.setattr("binex.cli.diff._run_diff", fake_run_diff)
    with patch("litellm.acompletion", _fake()):
        result = CliRunner().invoke(
            diff_cmd, ["run_a", "run_b", "--semantic", "--yes", "--no-rich"],
        )
    assert result.exit_code == 0
    assert "Semantic analysis used 1 judge call(s) on 'gpt-4o-mini'" in result.output


# ---------------------------------------------------------------------------
# `binex bisect --semantic`
# ---------------------------------------------------------------------------

def _bisect_stores():
    from tests.unit.cli.test_cli_bisect_semantic import _prose_runs
    return asyncio.run(_prose_runs())


def test_cli_bisect_json_includes_actual_spend() -> None:
    from binex.cli.main import cli

    runner = _separated_runner()
    with (
        patch("binex.cli.bisect._get_stores", return_value=_bisect_stores()),
        patch("litellm.acompletion", _fake()),
    ):
        result = runner.invoke(
            cli, ["bisect", "good", "bad", "--semantic", "--yes", "--json"],
        )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["semantic_spend"]["calls"] == 1
    assert data["semantic_spend"]["model"] == "gpt-4o-mini"
    assert "actual cost $" in result.stderr


def test_cli_bisect_without_semantic_has_no_spend_key() -> None:
    from binex.cli.main import cli

    runner = _separated_runner()
    with patch("binex.cli.bisect._get_stores", return_value=_bisect_stores()):
        result = runner.invoke(cli, ["bisect", "good", "bad", "--json"])
    assert "semantic_spend" not in json.loads(result.stdout)
