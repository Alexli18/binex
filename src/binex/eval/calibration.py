"""Judge calibration against human labels (#152).

A calibration set is a YAML file with a judge definition, written exactly as it
is used (a node assertion ``judge:`` block, or a suite ``type: llm_judge``
assert), and items labelled ``pass`` / ``fail`` by a human, each in a ``dev`` or
``test`` split. The judge runs through the same code as in a real run, so the
numbers describe the judge that will actually be used.

Rates are computed over the items the judge decided (``passed`` / ``failed``):

- TPR: the judge passes what humans pass, P(judge pass | human pass);
- TNR: the judge fails what humans fail, P(judge fail | human fail);
- agreement over all decided items.

Each comes with a 95% Wilson interval. ``unknown`` and ``error`` verdicts are
counted apart, per human label, and ``coverage`` (decided / total) is reported
next to the rates. Otherwise a judge that answered ``unknown`` on every hard
item would look perfect.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from binex.eval import checks
from binex.eval.models import EvalAssert
from binex.eval.stats import wilson_interval
from binex.models.assertion import Assertion
from binex.models.judge_options import JudgeOptions

Label = Literal["pass", "fail"]
Split = Literal["dev", "test"]
# After a stop, how long the calls already made may take to answer.
STOP_GRACE_SECONDS = 5.0
_JUDGE_ONLY = {"name", "judge", "judge_model", "judge_max_chars", "judge_options"}


class CalibrationItem(BaseModel):
    id: str
    output: Any
    label: Label
    split: Split = "dev"

    @property
    def text(self) -> str:
        """The output as the judge sees it (same rendering as node assertions)."""
        return checks.stringify(self.output)


class CalibrationSet(BaseModel):
    name: str
    judge: Assertion | EvalAssert
    items: list[CalibrationItem] = Field(default_factory=list)

    @field_validator("judge", mode="before")
    @classmethod
    def _judge_kind(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            raise ValueError("judge must be a mapping")
        if "type" in raw:
            if raw["type"] != "llm_judge":
                raise ValueError("a suite judge must be `type: llm_judge`")
            return EvalAssert(**raw)
        extra = set(raw) - _JUDGE_ONLY
        if extra or "judge" not in raw:
            raise ValueError(
                "a node judge takes only a judge block "
                f"(judge, judge_model, judge_max_chars, judge_options, name); got {sorted(raw)}"
            )
        return Assertion(**raw)

    @model_validator(mode="after")
    def _items(self) -> CalibrationSet:
        if not self.items:
            raise ValueError("a calibration set needs at least one item")
        seen: set[str] = set()
        for item in self.items:
            if item.id in seen:
                raise ValueError(f"duplicate item id {item.id!r}")
            seen.add(item.id)
        return self

    @property
    def kind(self) -> str:
        return "llm_judge" if isinstance(self.judge, EvalAssert) else "node_judge"

    @property
    def model(self) -> str:
        from binex.eval.judge import resolve_judge_model

        if isinstance(self.judge, EvalAssert):
            return self.judge.model or ""
        return resolve_judge_model(self.judge.judge_model)

    @property
    def rubric(self) -> str:
        if isinstance(self.judge, EvalAssert):
            return self.judge.prompt or ""
        return self.judge.judge or ""

    @property
    def options(self) -> JudgeOptions | None:
        if isinstance(self.judge, EvalAssert):
            return self.judge.options
        return self.judge.judge_options

    def select(self, split: str) -> list[CalibrationItem]:
        return [i for i in self.items if split == "all" or i.split == split]


def load_calibration_set(path: Path) -> CalibrationSet:
    """Load and validate a calibration YAML (``ValueError`` on any problem)."""
    data = yaml.safe_load(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("calibration file must be a mapping")
    try:
        return CalibrationSet(**data)
    except Exception as exc:  # pydantic ValidationError -> one readable error
        raise ValueError(str(exc)) from exc


def file_hash(path: Path) -> str:
    """Tells whether a calibration file changed since a report was made."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass(frozen=True)
class CalibrationVerdict:
    id: str
    label: str   # human: pass | fail
    status: str  # judge: passed | failed | unknown | error
    reason: str


def estimate(cal: CalibrationSet, items: list[CalibrationItem]) -> dict[str, Any]:
    """Pre-flight estimate of the judge calls (cost None when unpriced)."""
    from binex.eval.judge import clip_for_judge, resolve_judge_max_chars
    from binex.eval.judge_ledger import estimate_judge_cost, judge_completion_tokens
    from binex.model_catalog import is_reasoning_model
    from binex.trace.semantic_judge import count_tokens

    limit_field = (
        cal.judge.max_chars if isinstance(cal.judge, EvalAssert) else cal.judge.judge_max_chars
    )
    limit = resolve_judge_max_chars(limit_field)
    prompt_tokens = 0
    cost: float | None = 0.0
    for item in items:
        prompt = cal.rubric + "\n" + clip_for_judge(item.text, limit).text
        prompt_tokens += count_tokens(cal.model, prompt)
        each = estimate_judge_cost(cal.model, prompt, cal.options)
        cost = None if each is None or cost is None else cost + each
    completion = judge_completion_tokens(cal.model, cal.options) * len(items)
    return {
        "calls": len(items),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion,
        "total_tokens": prompt_tokens + completion,
        "cost": cost,
        "model": cal.model,
        "rpm": cal.options.rpm if cal.options else None,
        "reasoning": is_reasoning_model(cal.model),  # completion budgeted for reasoning (#158)
    }


async def _finish_or_stop(work: asyncio.Future[Any], stop: asyncio.Event) -> None:
    """Wait for *work*; once *stop* is set, for ``STOP_GRACE_SECONDS`` at most."""
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED)
        await asyncio.wait({work}, timeout=STOP_GRACE_SECONDS)
        if work.done():
            work.result()  # raises what a judge raised
    finally:
        stopped.cancel()
        if not work.done():
            # Cut off on purpose, so the CancelledError in its result is not looked at.
            work.cancel()
            await asyncio.wait({work})


async def run_calibration(
    cal: CalibrationSet, items: list[CalibrationItem], *, parallel: int = 4,
    on_verdict: Callable[[CalibrationVerdict], None] | None = None,
    stop: asyncio.Event | None = None,
) -> tuple[list[CalibrationVerdict], dict[str, Any]]:
    """Judge every item with the production judge; returns verdicts and spend.

    Setting *stop* ends it early: no new calls are made, calls already made get
    ``STOP_GRACE_SECONDS`` to answer (they are paid for), and the verdicts so
    far are returned.
    """
    from binex.eval.judge import make_judge
    from binex.eval.judge_ledger import JudgeLedger
    from binex.eval.suite_asserts import run_llm_judge
    from binex.models.execution import RunSummary
    from binex.stores.backends.memory import InMemoryExecutionStore

    # Spend is tracked by the same ledger as real runs, on a throwaway store.
    store = InMemoryExecutionStore()
    run_id = f"calibration_{uuid.uuid4().hex[:8]}"
    await store.create_run(RunSummary(
        run_id=run_id, workflow_name=cal.name, status="running", total_nodes=0,
    ))
    ledger = JudgeLedger(store, run_id, budget=None)
    sem = asyncio.Semaphore(max(1, parallel))

    done: dict[str, CalibrationVerdict] = {}

    async def judge_one(item: CalibrationItem) -> None:
        async with sem:
            if stop is not None and stop.is_set():
                return
            if isinstance(cal.judge, EvalAssert):
                result = await run_llm_judge(cal.judge, item.text, ledger=ledger)
                status, reason = result.status, result.reason
            else:
                judge = make_judge(ledger=ledger, task_id=f"{item.id}::judge")
                status, reason = await judge(cal.judge, item.text)
        done[item.id] = CalibrationVerdict(item.id, item.label, status, reason)
        if on_verdict is not None:
            on_verdict(done[item.id])

    work = asyncio.gather(*(judge_one(i) for i in items))
    if stop is None:
        await work
    else:
        await _finish_or_stop(work, stop)
    verdicts = [done[i.id] for i in items if i.id in done]
    records = await store.list_costs(run_id)
    unpriced = any(r.provenance == "unpriced" for r in records)
    spend = {
        "calls": len(records),
        "retries": ledger.retries,
        "prompt_tokens": sum(r.prompt_tokens or 0 for r in records),
        "completion_tokens": sum(r.completion_tokens or 0 for r in records),
        "cost": None if unpriced else sum(r.cost for r in records),
        "model": cal.model,
    }
    return verdicts, spend


def build_report(
    cal: CalibrationSet, split: str, verdicts: list[CalibrationVerdict], spend: dict[str, Any],
    *, planned: int,
) -> dict[str, Any]:
    """What `eval calibrate` prints. ``planned`` is there only after an early stop."""
    return {
        "name": cal.name, "judge_kind": cal.kind, "model": cal.model, "split": split,
        **compute_metrics(verdicts), "spend": spend,
        **({"planned": planned} if planned != len(verdicts) else {}),
    }


def stored_report(
    cal: CalibrationSet, report: dict[str, Any], *, path: Path, digest: str,
) -> dict[str, Any]:
    """*report* with what is needed to understand it later (#180)."""
    if isinstance(cal.judge, EvalAssert):
        max_chars = cal.judge.max_chars
    else:
        max_chars = cal.judge.judge_max_chars
    return {
        **report,
        "rubric": cal.rubric,
        "options": cal.options.model_dump(exclude_defaults=True) if cal.options else {},
        "max_chars": max_chars,
        "file": str(path.resolve()),
        "file_hash": digest,
    }


def judged_items(
    items: list[CalibrationItem], verdicts: list[CalibrationVerdict],
) -> list[dict[str, Any]]:
    """The outputs next to both verdicts, to read disagreements later (#180)."""
    outputs = {i.id: i for i in items}
    return [
        {
            "id": v.id, "split": outputs[v.id].split, "output": outputs[v.id].text,
            "label": v.label, "judge": v.status, "reason": v.reason,
        }
        for v in verdicts
    ]


def _rate(hits: int, n: int) -> tuple[float | None, list[float] | None]:
    if n == 0:
        return None, None
    return hits / n, list(wilson_interval(hits, n))


def compute_metrics(verdicts: list[CalibrationVerdict]) -> dict[str, Any]:
    """Confusion matrix, TPR/TNR/agreement with Wilson intervals, coverage."""
    decided = [v for v in verdicts if v.status in ("passed", "failed")]
    tp = sum(v.label == "pass" and v.status == "passed" for v in decided)
    fn = sum(v.label == "pass" and v.status == "failed" for v in decided)
    tn = sum(v.label == "fail" and v.status == "failed" for v in decided)
    fp = sum(v.label == "fail" and v.status == "passed" for v in decided)
    tpr, tpr_ci = _rate(tp, tp + fn)
    tnr, tnr_ci = _rate(tn, tn + fp)
    agreement, agreement_ci = _rate(tp + tn, len(decided))
    return {
        "total": len(verdicts),
        "decided": len(decided),
        "coverage": len(decided) / len(verdicts) if verdicts else None,
        "confusion": {"tp": tp, "fn": fn, "tn": tn, "fp": fp},
        "tpr": tpr, "tpr_ci": tpr_ci,
        "tnr": tnr, "tnr_ci": tnr_ci,
        "agreement": agreement, "agreement_ci": agreement_ci,
        "unknown": {lab: sum(v.label == lab and v.status == "unknown" for v in verdicts)
                    for lab in ("pass", "fail")},
        "error": {lab: sum(v.label == lab and v.status == "error" for v in verdicts)
                  for lab in ("pass", "fail")},
        "disagreements": [
            {"id": v.id, "label": v.label, "judge": v.status, "reason": v.reason}
            for v in decided
            if (v.label == "pass") != (v.status == "passed")
        ],
        "undecided": [
            {"id": v.id, "label": v.label, "judge": v.status, "reason": v.reason}
            for v in verdicts if v.status not in ("passed", "failed")
        ],
    }


__all__ = [
    "CalibrationItem",
    "CalibrationSet",
    "CalibrationVerdict",
    "build_report",
    "compute_metrics",
    "estimate",
    "file_hash",
    "judged_items",
    "load_calibration_set",
    "run_calibration",
    "stored_report",
]
