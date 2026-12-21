"""#154: a judge that lacks the evidence to decide answers ``unknown``.

``unknown`` is not a pass, not a rejection, and not an error (the call or the
parsing failed). It blocks the node / fails the case, and is reported apart.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from binex.eval.judge import apply_truncation, clip_for_judge, make_judge, parse_verdict
from binex.eval.models import EvalAssert
from binex.eval.node_assertions import JudgeStatus, evaluate_assertions, summarize_failures
from binex.models.assertion import Assertion

# ---------------------------------------------------------------------------
# Node judge: text protocol PASS / FAIL / UNKNOWN
# ---------------------------------------------------------------------------


def test_parse_verdict_unknown() -> None:
    assert parse_verdict("UNKNOWN: the output is cut off") == (
        "unknown", "the output is cut off",
    )
    assert parse_verdict("unknown") == ("unknown", "unknown")
    assert parse_verdict("PASS: ok") == ("passed", "ok")  # unchanged
    assert parse_verdict("maybe?")[0] == "error"          # unchanged


def test_judge_prompt_offers_unknown() -> None:
    from binex.eval import judge as judge_mod

    assert "UNKNOWN" in judge_mod._SYSTEM


@pytest.mark.asyncio
async def test_node_judge_returns_unknown() -> None:
    reply = {"choices": [{"message": {"content": "UNKNOWN: not enough context"}}]}
    with patch("litellm.acompletion", AsyncMock(return_value=reply)):
        status, reason = await make_judge()(Assertion(judge="cites a source"), "text")
    assert (status, reason) == ("unknown", "not enough context")


def test_unknown_on_truncated_output_stays_unknown_with_a_note() -> None:
    clip = clip_for_judge("x" * 9000, 8000)
    assert apply_truncation("unknown", "cut off", clip, "judge_max_chars") == (
        "unknown", "cut off (judged first 8000 of 9000 chars)",
    )


@pytest.mark.asyncio
async def test_unknown_blocks_with_its_own_status_and_tag() -> None:
    async def judge(assertion: Assertion, content: str) -> tuple[JudgeStatus, str]:
        return "unknown", "the output is truncated mid-sentence"

    [outcome] = await evaluate_assertions(
        [Assertion(name="polite", judge="be polite")], content="hi", judge=judge,
    )
    assert outcome.status == "unknown" and outcome.passed is False
    assert outcome.detail == "judge could not decide: the output is truncated mid-sentence"
    assert summarize_failures([outcome]) == (
        "polite: [unknown] judge could not decide: the output is truncated mid-sentence"
    )


# ---------------------------------------------------------------------------
# Suite judge: {"verdict": "pass"|"fail"|"unknown"}, legacy {"pass": bool}
# ---------------------------------------------------------------------------

async def _suite(reply: str):
    from binex.eval.suite_asserts import _eval_llm_judge

    resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])
    mock = AsyncMock(return_value=resp)
    with patch("litellm.acompletion", mock):
        result = await _eval_llm_judge(
            0, EvalAssert(type="llm_judge", prompt="ok?", model="m"), "output",
        )
    return result, mock


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, status", [
    ('{"verdict": "pass", "reason": "cites"}', "passed"),
    ('{"verdict": "fail", "reason": "no source"}', "failed"),
    ('{"verdict": "unknown", "reason": "output is cut off"}', "unknown"),
    ('{"verdict": " UNKNOWN ", "reason": "x"}', "unknown"),
    ('{"pass": true, "reason": "legacy"}', "passed"),
    ('{"pass": false, "reason": "legacy"}', "failed"),
    ('{"verdict": "pass", "pass": true, "reason": "consistent"}', "passed"),
])
async def test_suite_verdicts(reply: str, status: str) -> None:
    result, _ = await _suite(reply)
    assert result.status == status, result.reason


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, message", [
    ('{"verdict": "maybe"}', "invalid \"verdict\": 'maybe'"),
    ('{"verdict": true}', "invalid \"verdict\": True"),
    ('{"verdict": "pass", "pass": false}', "contradicts"),
    ('{"reason": "no verdict at all"}', "has neither \"verdict\" nor \"pass\""),
])
async def test_suite_bad_verdicts_are_errors(reply: str, message: str) -> None:
    result, _ = await _suite(reply)
    assert result.status == "error"
    assert message in result.reason


@pytest.mark.asyncio
async def test_suite_prompt_asks_for_verdict() -> None:
    _, mock = await _suite('{"verdict": "pass", "reason": "x"}')
    system = mock.await_args.kwargs["messages"][0]["content"]
    assert '"verdict"' in system and "unknown" in system
