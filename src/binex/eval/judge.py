"""LLM-as-judge for assertions (issue #60).

A thin, dependency-light judge: given a rubric and a node's output, ask a model
to answer PASS or FAIL with a one-line reason. Isolated from
:mod:`binex.eval.node_assertions` (which stays pure) and injected as a ``JudgeFn``.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from binex.eval.judge_call import JudgeReplyError, JudgeSkippedError, call_judge
from binex.eval.node_assertions import JudgeFn, JudgeStatus
from binex.models.assertion import Assertion

if TYPE_CHECKING:
    from binex.eval.judge_ledger import JudgeLedger

logger = logging.getLogger(__name__)

DEFAULT_JUDGE_MODEL = "gpt-4o-mini"

_SYSTEM = (
    "You are a strict evaluation judge. Given a RUBRIC and the OUTPUT of an "
    "automated step, decide whether the output satisfies the rubric. Reply with "
    "a single line: 'PASS: <reason>' or 'FAIL: <reason>'. If the output does not "
    "contain enough information to decide, reply 'UNKNOWN: <what is missing>' "
    "instead of guessing. Be concise."
)

_SYSTEM_VERDICT_LAST = (
    "You are a strict evaluation judge. Given a RUBRIC and the OUTPUT of an "
    "automated step, decide whether the output satisfies the rubric. First "
    "reason briefly about the evidence. Then write the verdict on the last line, "
    "on its own: 'PASS: <reason>' or 'FAIL: <reason>'. If the output does not "
    "contain enough information to decide, make the last line "
    "'UNKNOWN: <what is missing>' instead of guessing. Write nothing after it."
)

DEFAULT_JUDGE_MAX_CHARS = 8000
_MAX_CHARS_ENV = "BINEX_JUDGE_MAX_CHARS"


def resolve_judge_model(model: str | None) -> str:
    """Pick the judge model: explicit > env override > default."""
    return model or os.environ.get("BINEX_JUDGE_MODEL") or DEFAULT_JUDGE_MODEL


def resolve_judge_max_chars(explicit: int | None) -> int:
    """How much output a judge sees: explicit > $BINEX_JUDGE_MAX_CHARS > 8000.

    An env value that is not a positive integer raises ``ValueError`` rather
    than silently falling back to the default.
    """
    if explicit is not None:
        return explicit
    raw = os.environ.get(_MAX_CHARS_ENV)
    if raw is None:
        return DEFAULT_JUDGE_MAX_CHARS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        raise ValueError(f"{_MAX_CHARS_ENV}={raw!r} is not a positive integer")
    return value


@dataclass(frozen=True)
class JudgeInput:
    """The part of an output a judge is shown, and how much was left out."""

    text: str
    total_chars: int
    limit: int

    @property
    def truncated(self) -> bool:
        return self.total_chars > self.limit

    def note(self) -> str:
        return f"judged first {self.limit} of {self.total_chars} chars"


def clip_for_judge(content: str, limit: int) -> JudgeInput:
    """Cut ``content`` to ``limit`` characters for the judge prompt."""
    return JudgeInput(text=content[:limit], total_chars=len(content), limit=limit)


def apply_truncation(
    status: JudgeStatus, reason: str, clip: JudgeInput, limit_field: str,
) -> tuple[JudgeStatus, str]:
    """Adjust a verdict for output the judge only partly saw (#146).

    A FAIL stands — the problem is in the visible part. A PASS cannot be
    trusted, since the rest was never seen, so it becomes ``error``.
    ``limit_field`` names the setting that raises the limit, for the message.
    """
    if not clip.truncated:
        return status, reason
    if status == "passed":
        return "error", (
            f"output truncated to {clip.limit} of {clip.total_chars} chars; "
            f"PASS on partial output is not trusted (raise {limit_field})"
        )
    return status, f"{reason} ({clip.note()})"


def parse_verdict(text: str) -> tuple[JudgeStatus, str]:
    """Parse a judge reply into (status, reason).

    An ambiguous reply is ``error``: it still blocks the node (fail closed), but
    is not counted as the judge rejecting the output.
    """
    stripped = text.strip()
    lowered = stripped.lower()
    if lowered.startswith("pass"):
        return "passed", stripped[4:].lstrip(": ").strip() or "pass"
    if lowered.startswith("fail"):
        return "failed", stripped[4:].lstrip(": ").strip() or "fail"
    if lowered.startswith("unknown"):
        return "unknown", stripped[7:].lstrip(": ").strip() or "unknown"
    return "error", f"unparseable judge reply: {stripped[:120]!r}"


# The verdict word, optionally after "Verdict:" and inside Markdown emphasis, then
# a separator or the end of the line: "PASS or FAIL" and "PASS/FAIL" do not match.
_LAST_LINE_RE = re.compile(
    r"[\s*_`#>]*(?:(?:final\s+)?verdict[\s*_`]*:)?[\s*_`]*"
    r"(pass|fail|unknown)[*_`]*\s*(?:[:.,\u2013\u2014-][\s*_`]*(.*))?",
    re.IGNORECASE,
)
_VERDICT_STATUS: dict[str, JudgeStatus] = {
    "pass": "passed", "fail": "failed", "unknown": "unknown",
}
_REASONING_TAIL_CHARS = 300


def parse_last_verdict(text: str) -> tuple[JudgeStatus, str]:
    """Parse a reply that reasons first and ends with the verdict line (#171).

    Only the last non-empty line counts: a verdict word inside the reasoning
    ("this is not a PASS") is never taken for the verdict. Without a reason on
    that line, the end of the reasoning is the reason.
    """
    reasoning, _, last = text.strip().rpartition("\n")
    match = _LAST_LINE_RE.fullmatch(last.strip())
    if match is None:
        return "error", f"unparseable judge reply: no verdict on the last line: {last[:120]!r}"
    word = match.group(1).lower()
    reason = (match.group(2) or "").strip() or reasoning.strip()[-_REASONING_TAIL_CHARS:]
    return _VERDICT_STATUS[word], reason or word


def make_judge(
    default_model: str | None = None,
    *,
    ledger: JudgeLedger | None = None,
    task_id: str = "judge",
) -> JudgeFn:
    """Build a ``JudgeFn``. The model is resolved per-assertion (``judge_model``),
    falling back to ``default_model``/env/default. A call that fails returns
    ``error`` — it blocks the node, but is distinguishable from a rejection.

    With a ``ledger`` (#147) every call is checked against the run's budget
    first and its actual spend is recorded under ``task_id``.
    """

    async def _judge(assertion: Assertion, content: str) -> tuple[JudgeStatus, str]:
        resolved = resolve_judge_model(assertion.judge_model or default_model)
        rubric = assertion.judge or ""
        try:
            limit = resolve_judge_max_chars(assertion.judge_max_chars)
        except ValueError as exc:
            return "error", str(exc)
        clip = clip_for_judge(content, limit)
        user = f"RUBRIC:\n{rubric}\n\nOUTPUT:\n{clip.text}"
        options = assertion.judge_options
        verdict_last = options is not None and options.verdict == "last"
        try:
            reply = await call_judge(
                resolved, _SYSTEM_VERDICT_LAST if verdict_last else _SYSTEM, user,
                options=options, ledger=ledger, task_id=task_id,
            )
        except (JudgeSkippedError, JudgeReplyError) as exc:
            return "error", str(exc)
        except Exception as exc:  # noqa: BLE001 — judge must never crash the run
            logger.warning("judge call failed (%s): %s", resolved, exc)
            return "error", f"{type(exc).__name__}: {exc}"
        status, reason = parse_last_verdict(reply) if verdict_last else parse_verdict(reply)
        return apply_truncation(status, reason, clip, "judge_max_chars")

    return _judge


__all__ = [
    "DEFAULT_JUDGE_MAX_CHARS",
    "DEFAULT_JUDGE_MODEL",
    "JudgeInput",
    "apply_truncation",
    "clip_for_judge",
    "make_judge",
    "parse_last_verdict",
    "parse_verdict",
    "resolve_judge_max_chars",
    "resolve_judge_model",
]
