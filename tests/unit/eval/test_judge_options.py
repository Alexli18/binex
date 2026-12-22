"""#171: judge options, reasoning-first verdicts, throttle and estimates."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from binex.eval import judge_call
from binex.eval.judge import make_judge, parse_last_verdict
from binex.eval.judge_ledger import judge_completion_tokens
from binex.eval.models import EvalAssert
from binex.eval.suite_asserts import run_llm_judge
from binex.llm_retry import no_sdk_retry
from binex.models.assertion import Assertion
from binex.models.judge_options import JudgeOptions

OPTIONS = {
    "max_tokens": 512, "reasoning_effort": "low", "timeout": 30, "api_base": "http://x/v1",
    "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
}


def _reply(content: str | None, finish: str | None = "stop") -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


async def _ask(kind: str, mock: AsyncMock, **options) -> tuple[str, str]:
    """Run either judge with the same options."""
    with patch("litellm.acompletion", mock):
        if kind == "node":
            assertion = Assertion(judge="polite", judge_model="gpt-4o-mini", judge_options=options)
            return await make_judge()(assertion, "text")
        assert_def = EvalAssert(
            type="llm_judge", prompt="polite?", model="gpt-4o-mini", options=options,
        )
        result = await run_llm_judge(assert_def, "text")
        return result.status, result.reason


both = pytest.mark.parametrize("kind, ok", [
    ("node", "PASS: fine"), ("suite", '{"verdict": "pass", "reason": "fine"}'),
])


@both
async def test_options_reach_litellm(kind: str, ok: str) -> None:
    mock = AsyncMock(return_value=_reply(ok))
    assert await _ask(kind, mock, **OPTIONS) == ("passed", "fine")
    kwargs = mock.await_args.kwargs
    assert {k: kwargs[k] for k in OPTIONS} == OPTIONS
    assert kwargs["max_retries"] == 0  # no retries hidden inside the SDK
    assert not {"rpm", "verdict", "max_attempts"} & set(kwargs)


@both
async def test_unset_options_are_not_sent(kind: str, ok: str) -> None:
    mock = AsyncMock(return_value=_reply(ok))
    await _ask(kind, mock)
    assert not set(OPTIONS) & set(mock.await_args.kwargs)


@pytest.mark.parametrize("model, allowed", [
    ("nvidia_nim/m", True), ("anthropic/m", False), ("ollama/m", False), ("nonsense/m", False),
])
def test_max_retries_is_forced_only_where_it_cannot_leak(model: str, allowed: bool) -> None:
    kwargs = no_sdk_retry(model, None)
    assert kwargs["max_retries"] == 0
    assert ("allowed_openai_params" in kwargs) is allowed


@both
@pytest.mark.parametrize("content, finish", [
    (None, "stop"), ("  ", "stop"), (None, "length"), ("VERDICT", "length"),
])
async def test_empty_or_truncated_reply(kind: str, ok: str, content, finish) -> None:
    # Even a visible verdict does not count when the reply was cut off.
    text = ok if content == "VERDICT" else content
    status, reason = await _ask(kind, AsyncMock(return_value=_reply(text, finish)))
    assert status == "error"
    assert reason.startswith("empty_or_truncated_reply")
    assert ("max_tokens" in reason) is (finish == "length")


@pytest.mark.parametrize("text, expected", [
    ("It thanks the user.\nPASS: polite", ("passed", "polite")),
    ("Not a PASS at first sight.\n\n**FAIL:** rude\n", ("failed", "rude")),
    ("Reasons.\nVerdict: UNKNOWN - no context", ("unknown", "no context")),
    ("Clearly rude.\n**FAIL**", ("failed", "Clearly rude.")),
    ("PASS", ("passed", "pass")),
])
def test_last_verdict(text: str, expected: tuple[str, str]) -> None:
    assert parse_last_verdict(text) == expected


@pytest.mark.parametrize("text", [
    "PASS: polite\nBut on reflection I am not sure.",
    "Hmm.\nThis is not a PASS",
    "Hmm.\nPASS or FAIL: hard to say",
    "Hmm.\nPASS/FAIL",
    "Hmm.\nPassable",
])
def test_no_verdict_on_the_last_line_is_an_error(text: str) -> None:
    status, reason = parse_last_verdict(text)
    assert status == "error" and "no verdict on the last line" in reason


async def test_node_verdict_last_end_to_end() -> None:
    mock = AsyncMock(return_value=_reply("PASS would need a thank you.\nFAIL: none given"))
    assert await _ask("node", mock, verdict="last") == ("failed", "none given")
    assert "on the last line" in mock.await_args.kwargs["messages"][0]["content"]


@pytest.mark.parametrize("text, status", [
    ('{"reason": "r", "verdict": "fail"}', "failed"),
    ('I might say {"verdict": "pass"} but no.\n```json\n{"reason": "r", "verdict": "fail"}\n```',
     "failed"),
    ('{"reason": "has {braces}", "verdict": "pass"}', "passed"),
    ('Example: {"verdict": "pass"} is what I would say if it were polite.', "error"),
])
async def test_suite_verdict_last(text: str, status: str) -> None:
    mock = AsyncMock(return_value=_reply(text))
    assert (await _ask("suite", mock, verdict="last"))[0] == status
    system = mock.await_args.kwargs["messages"][0]["content"]
    assert system.index('"reason"') < system.index('"verdict"')


@pytest.mark.parametrize("bad", [
    {"max_token": 5}, {"api_key": "k"}, {"verdict": "middle"}, {"max_attempts": 0}, {"rpm": 0},
])
def test_bad_options_are_rejected(bad: dict) -> None:
    with pytest.raises(ValidationError):
        JudgeOptions(**bad)


def test_options_need_a_judge() -> None:
    with pytest.raises(ValidationError, match="judge_options requires"):
        Assertion(contains="x", judge_options={})
    with pytest.raises(ValidationError, match="'options' applies only"):
        EvalAssert(type="contains", value="x", options={})


def test_throttle_spaces_calls_per_key(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(judge_call.time, "monotonic", lambda: clock.now)
    throttle = judge_call.RateThrottle()
    assert [throttle.claim(("m", None), 30) for _ in range(3)] == [0, 2, 4]
    assert throttle.claim(("m", "http://other"), 30) == 0
    clock.now = 200.0
    assert throttle.claim(("m", None), 30) == 0  # idle time is not saved up


async def test_retries_take_a_throttle_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    throttle = judge_call.RateThrottle()
    claimed: list[float] = []

    def claim(key, rpm):
        claimed.append(rpm)
        return 0.0

    monkeypatch.setattr(throttle, "claim", claim)
    monkeypatch.setattr(judge_call, "_throttle", throttle)
    monkeypatch.setattr(judge_call, "RETRY_BACKOFF", 0)
    mock = AsyncMock(side_effect=[ConnectionError("x"), _reply("PASS: ok")])
    assert (await _ask("node", mock, rpm=10))[0] == "passed"
    assert claimed == [10, 10]


async def test_cancelled_retry_wait_frees_the_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    from binex.eval.judge_ledger import JudgeLedger
    from binex.models.cost import BudgetConfig
    from binex.stores.backends.memory import InMemoryExecutionStore

    monkeypatch.setattr("binex.eval.judge_ledger.estimate_judge_cost", lambda *_: 0.1)
    monkeypatch.setattr(judge_call, "RETRY_BACKOFF", 60)
    ledger = JudgeLedger(InMemoryExecutionStore(), "r", BudgetConfig(max_cost=1.0))
    called = asyncio.Event()

    async def failing(**_):
        called.set()
        raise ConnectionError("down")

    with patch("litellm.acompletion", failing):
        task = asyncio.create_task(judge_call.call_judge("gpt-4o-mini", "s", "u", ledger=ledger))
        await asyncio.wait_for(called.wait(), 10)
        assert ledger.reserved == pytest.approx(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert ledger.reserved == 0


def test_estimate_follows_the_options() -> None:
    model = "gpt-4o-mini"
    assert judge_completion_tokens(model) == 80
    assert judge_completion_tokens(model, JudgeOptions(verdict="last")) == 400
    assert judge_completion_tokens(model, JudgeOptions(verdict="last", max_tokens=50)) == 50


def test_options_survive_a_json_round_trip() -> None:
    a = Assertion(judge="r", judge_options={"rpm": 10, "extra_body": {"a": 1}})
    assert Assertion(**json.loads(a.model_dump_json())) == a
