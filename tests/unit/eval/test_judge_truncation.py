"""#146: judges see a bounded prefix of the output, and say so.

A FAIL on the visible part stands; a PASS on a cut output is an ``error``
(the rest was never seen). The limit is per-assertion > BINEX_JUDGE_MAX_CHARS
> 8000, shared by the node judge and the eval-suite llm_judge.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from binex.eval.judge import (
    DEFAULT_JUDGE_MAX_CHARS,
    apply_truncation,
    clip_for_judge,
    make_judge,
    resolve_judge_max_chars,
)
from binex.eval.models import EvalAssert
from binex.models.assertion import Assertion

# ---------------------------------------------------------------------------
# helpers: clip / resolve / apply
# ---------------------------------------------------------------------------


def test_short_output_is_not_clipped() -> None:
    clip = clip_for_judge("hello", 10)
    assert (clip.text, clip.total_chars, clip.truncated) == ("hello", 5, False)


def test_output_exactly_at_limit_is_not_clipped() -> None:
    assert clip_for_judge("x" * 10, 10).truncated is False


def test_long_output_is_clipped_to_limit() -> None:
    clip = clip_for_judge("x" * 10 + "ERROR", 10)
    assert clip.text == "x" * 10
    assert (clip.total_chars, clip.limit, clip.truncated) == (15, 10, True)


def test_limit_resolution_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BINEX_JUDGE_MAX_CHARS", raising=False)
    assert resolve_judge_max_chars(None) == DEFAULT_JUDGE_MAX_CHARS == 8000
    monkeypatch.setenv("BINEX_JUDGE_MAX_CHARS", "300")
    assert resolve_judge_max_chars(None) == 300
    assert resolve_judge_max_chars(50) == 50


@pytest.mark.parametrize("raw", ["abc", "0", "-5", "1.5", ""])
def test_invalid_env_limit_is_rejected(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("BINEX_JUDGE_MAX_CHARS", raw)
    with pytest.raises(ValueError, match="BINEX_JUDGE_MAX_CHARS"):
        resolve_judge_max_chars(None)


def test_untruncated_verdicts_are_unchanged() -> None:
    clip = clip_for_judge("short", 100)
    assert apply_truncation("passed", "ok", clip, "judge_max_chars") == ("passed", "ok")
    assert apply_truncation("failed", "bad", clip, "judge_max_chars") == ("failed", "bad")


def test_pass_on_truncated_output_becomes_error() -> None:
    clip = clip_for_judge("x" * 12000, 8000)
    status, reason = apply_truncation("passed", "polite", clip, "judge_max_chars")
    assert status == "error"
    assert "truncated to 8000 of 12000 chars" in reason
    assert "PASS on partial output is not trusted" in reason
    assert "judge_max_chars" in reason


def test_fail_on_truncated_output_stands_with_a_note() -> None:
    clip = clip_for_judge("x" * 12000, 8000)
    status, reason = apply_truncation("failed", "rude tone", clip, "judge_max_chars")
    assert status == "failed"
    assert reason == "rude tone (judged first 8000 of 12000 chars)"


def test_error_on_truncated_output_keeps_its_cause() -> None:
    clip = clip_for_judge("x" * 12000, 8000)
    status, reason = apply_truncation("error", "timeout", clip, "max_chars")
    assert status == "error"
    assert reason.startswith("timeout")
    assert "8000 of 12000" in reason


# ---------------------------------------------------------------------------
# node judge (make_judge) — litellm stubbed, judge real
# ---------------------------------------------------------------------------

def _reply(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


@pytest.fixture(autouse=True)
def _no_env_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BINEX_JUDGE_MAX_CHARS", raising=False)


@pytest.mark.asyncio
async def test_issue_repro_error_after_8000_chars_is_not_a_pass() -> None:
    """The exact case from #146: 8000 chars, then ERROR; the stub says PASS."""
    mock = AsyncMock(return_value=_reply("PASS: fine"))
    with patch("litellm.acompletion", mock):
        status, reason = await make_judge()(Assertion(judge="no errors"), "x" * 8000 + "ERROR")

    sent = mock.await_args.kwargs["messages"][1]["content"]
    assert "ERROR" not in sent
    assert status == "error"
    assert "truncated to 8000 of 8005 chars" in reason


@pytest.mark.asyncio
async def test_node_judge_fail_on_truncated_output_stands() -> None:
    with patch("litellm.acompletion", AsyncMock(return_value=_reply("FAIL: rude"))):
        status, reason = await make_judge()(Assertion(judge="polite"), "x" * 9000)
    assert status == "failed"
    assert reason == "rude (judged first 8000 of 9000 chars)"


@pytest.mark.asyncio
async def test_per_assertion_limit_lets_the_judge_see_everything() -> None:
    mock = AsyncMock(return_value=_reply("PASS: fine"))
    content = "x" * 8000 + "TAIL"
    with patch("litellm.acompletion", mock):
        status, _ = await make_judge()(
            Assertion(judge="ok", judge_max_chars=20000), content,
        )
    assert status == "passed"
    assert content in mock.await_args.kwargs["messages"][1]["content"]


@pytest.mark.asyncio
async def test_env_limit_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_JUDGE_MAX_CHARS", "100")
    mock = AsyncMock(return_value=_reply("PASS: fine"))
    with patch("litellm.acompletion", mock):
        status, _ = await make_judge()(Assertion(judge="ok"), "y" * 150)
    sent = mock.await_args.kwargs["messages"][1]["content"]
    assert "y" * 100 in sent and "y" * 101 not in sent
    assert status == "error"


@pytest.mark.asyncio
async def test_invalid_env_limit_is_a_judge_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_JUDGE_MAX_CHARS", "lots")
    mock = AsyncMock(return_value=_reply("PASS: fine"))
    with patch("litellm.acompletion", mock):
        status, reason = await make_judge()(Assertion(judge="ok"), "short")
    assert status == "error"
    assert "BINEX_JUDGE_MAX_CHARS" in reason
    mock.assert_not_awaited()


def test_judge_max_chars_requires_a_rubric() -> None:
    with pytest.raises(ValueError, match="judge_max_chars requires a judge"):
        Assertion(contains="x", judge_max_chars=100)


@pytest.mark.parametrize("bad", [0, -1])
def test_judge_max_chars_must_be_positive(bad: int) -> None:
    with pytest.raises(ValueError):
        Assertion(judge="ok", judge_max_chars=bad)


# ---------------------------------------------------------------------------
# suite llm_judge — same rule, `max_chars` on the assert
# ---------------------------------------------------------------------------

def _suite_reply(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


async def _suite_judge(content: str, reply: str, **kw):
    from binex.eval.suite_asserts import _eval_llm_judge

    mock = AsyncMock(return_value=_suite_reply(reply))
    with patch("litellm.acompletion", mock):
        result = await _eval_llm_judge(
            0, EvalAssert(type="llm_judge", prompt="ok?", model="m", **kw), content,
        )
    return result, mock


@pytest.mark.asyncio
async def test_suite_judge_pass_on_truncated_output_is_error() -> None:
    result, mock = await _suite_judge("z" * 8000 + "ERROR", '{"pass": true, "reason": "ok"}')
    assert result.status == "error"
    assert "truncated to 8000 of 8005 chars" in result.reason
    assert "max_chars" in result.reason
    assert "ERROR" not in mock.await_args.kwargs["messages"][1]["content"]


@pytest.mark.asyncio
async def test_suite_judge_fail_on_truncated_output_stands() -> None:
    result, _ = await _suite_judge("z" * 9000, '{"pass": false, "reason": "bad"}')
    assert result.status == "failed"
    assert result.reason == "bad (judged first 8000 of 9000 chars)"


@pytest.mark.asyncio
async def test_suite_judge_max_chars_raises_the_limit() -> None:
    result, _ = await _suite_judge(
        "z" * 9000, '{"pass": true, "reason": "ok"}', max_chars=10000,
    )
    assert result.status == "passed"


def test_max_chars_only_for_llm_judge() -> None:
    with pytest.raises(ValueError, match="max_chars"):
        EvalAssert(type="contains", value="x", max_chars=10)


@pytest.mark.parametrize("bad", [0, -1])
def test_suite_max_chars_must_be_positive(bad: int) -> None:
    with pytest.raises(ValueError):
        EvalAssert(type="llm_judge", prompt="p", model="m", max_chars=bad)
