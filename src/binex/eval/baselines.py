"""Reference runs: blessing them, and resolving them whichever eval system named one.

`binex eval bless` records `(suite, case) -> run_id`; `binex eval golden
--baseline` wants a run id. They describe the same thing — a stored reference
run — so a baseline blessed for a suite is addressable as a golden baseline
without looking the id up by hand.

The other direction already works: `binex eval bless --run <id>` blesses any run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from binex.stores.execution_store import ExecutionStore


class BaselineStore(Protocol):
    """The slice of the execution store this module needs."""

    async def get_baselines(self, suite_name: str) -> dict[str, str]:
        ...


class BaselineNotFoundError(ValueError):
    """Raised when a `suite:case` reference names nothing blessed."""


async def resolve_baseline(ref: str, exec_store: BaselineStore | Any) -> str:
    """Resolve a baseline reference to a run id.

    ``run_abc123``        — a run id, returned unchanged (no store access).
    ``suite:case``        — the run blessed for that case.

    The split is on the *first* colon, so a case id may itself contain colons.
    """
    if ":" not in ref:
        return ref

    suite_name, _, case_id = ref.partition(":")
    baselines = await exec_store.get_baselines(suite_name)
    run_id = baselines.get(case_id)
    if run_id is None:
        raise BaselineNotFoundError(
            f"No blessed baseline for case '{case_id}' in suite '{suite_name}'. "
            f"Run `binex eval bless <suite.yaml> --case {case_id}` first, "
            f"or pass a run id directly."
        )
    return run_id



class BlessRefusedError(ValueError):
    """The run cannot be the baseline of this suite and case."""


async def bless_run(
    store: ExecutionStore, suite_name: str, case_id: str, run_id: str, *, force: bool = False,
) -> None:
    """Make *run_id* the baseline of a case.

    Raises ``BlessRefusedError`` for a run of another suite or case, or one that
    is not stored; ``force`` skips that check.
    """
    if not force:
        run = await store.get_run(run_id)
        if run is None or (run.eval_suite_id, run.eval_case_id) != (suite_name, case_id):
            raise BlessRefusedError(
                f"Run '{run_id}' is not tagged with suite='{suite_name}' case='{case_id}'"
            )
    await store.set_baseline(suite_name, case_id, run_id)


async def latest_passing_trial(
    store: ExecutionStore, suite_name: str, case_id: str, *, warn: Callable[[str], None],
) -> str | None:
    """Run to bless for a case, from the latest suite execution that ran it.

    Returns the run id of that execution's last passing trial (#151), ``""``
    when it had no passing trial, or ``None`` when no stored result covers the
    case. Results saved before #151 have no ``trials`` and count as one trial:
    the case run, passing when its verdict was not ``fail``.
    """
    for record in await store.list_eval_results(limit=50, suite_name=suite_name):
        if record["payload"] is None:
            warn(f"skipping eval execution '{record['id']}': its stored result is damaged")
            continue
        case = next(
            (c for c in record["payload"].get("cases", []) if c.get("case_id") == case_id),
            None,
        )
        if case is None:
            continue
        trials = case.get("trials") or [{
            "run_id": case.get("run_id"),
            "outcome": "fail" if case.get("verdict") == "fail" else "pass",
        }]
        passing = [t["run_id"] for t in trials if t.get("outcome") == "pass" and t.get("run_id")]
        return passing[-1] if passing else ""
    return None


__all__ = [
    "BaselineNotFoundError",
    "BaselineStore",
    "BlessRefusedError",
    "bless_run",
    "latest_passing_trial",
    "resolve_baseline",
]
