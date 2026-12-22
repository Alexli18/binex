"""Comparing two stored suite executions, for the CLI and the web API.

The statistics live in :mod:`binex.eval.stats`; this module finds the two
executions and says, by exception type, why a pair cannot be compared.
"""

from __future__ import annotations

from typing import Any, Protocol

from binex.eval.stats import compare_results

ALIASES = ("latest", "previous")


class EvalResultStore(Protocol):
    """The slice of the execution store this module needs."""

    async def list_eval_results(
        self, limit: int = 50, suite_name: str | None = None,
    ) -> list[dict[str, Any]]:
        ...

    async def get_eval_result(self, result_id: str) -> dict[str, Any] | None:
        ...


class ExecutionNotFoundError(LookupError):
    """No stored execution has this id (or alias)."""


class ExecutionUnreadableError(LookupError):
    """The execution is stored, but its result is damaged (#177)."""


async def compare_executions(
    store: EvalResultStore, ref_a: str, ref_b: str, *, suite_name: str | None = None,
) -> dict[str, Any]:
    """Load two executions and compare them; the result is JSON-ready.

    A reference is an execution id, or with ``suite_name`` also 'latest' /
    'previous' of that suite. Raises ``SuiteMismatchError`` when the executions
    belong to different suites. The caller closes the store.
    """
    recent = await store.list_eval_results(limit=2, suite_name=suite_name) if suite_name else []

    async def load(ref: str) -> dict[str, Any]:
        record: dict[str, Any] | None
        if suite_name and ref in ALIASES:
            index = ALIASES.index(ref)
            if len(recent) <= index:
                raise ExecutionNotFoundError(
                    f"suite '{suite_name}' has no '{ref}' execution recorded"
                )
            record = recent[index]
        else:
            record = await store.get_eval_result(ref)
            if record is None:
                raise ExecutionNotFoundError(f"eval execution '{ref}' not found")
        if record["payload"] is None:
            raise ExecutionUnreadableError(
                f"eval execution '{record['id']}' cannot be read: its stored result is damaged"
            )
        return {**record["payload"], "id": record["id"], "executed_at": record["executed_at"]}

    return compare_results(await load(ref_a), await load(ref_b))


__all__ = [
    "ALIASES",
    "EvalResultStore",
    "ExecutionNotFoundError",
    "ExecutionUnreadableError",
    "compare_executions",
]
