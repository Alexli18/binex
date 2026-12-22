"""Eval REST API endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from binex.cli import get_stores
from binex.ui.api.errors import APIError

router = APIRouter(prefix="/eval", tags=["eval"])


def _get_stores() -> Any:
    """Create default stores. Extracted for test patching."""
    return get_stores()


@router.get("/executions")
async def list_eval_executions(
    limit: int = Query(default=50, ge=1, le=500),
    suite: str | None = Query(default=None),
) -> dict[str, Any]:
    """List recent eval suite executions (newest first)."""
    exec_store, _ = _get_stores()
    try:
        rows = await exec_store.list_eval_results(limit=limit, suite_name=suite)
    finally:
        await exec_store.close()

    executions = []
    for row in rows:
        payload = row["payload"]  # None: the stored row is damaged (#177)
        counts = payload or {}
        executions.append({
            "id": row["id"],
            "suite_name": row["suite_name"],
            "executed_at": row["executed_at"],
            "readable": payload is not None,
            **{
                key: counts.get(key)
                for key in ("total", "passed", "failed", "no_baseline", "total_cost")
            },
        })
    return {"executions": executions}


@router.get("/executions/{result_id}")
async def get_eval_execution(result_id: str) -> dict[str, Any]:
    """Get full EvalResult payload for a specific execution."""
    exec_store, _ = _get_stores()
    try:
        row = await exec_store.get_eval_result(result_id)
    finally:
        await exec_store.close()

    if row is None:
        raise APIError(404, "eval_result_not_found", f"Eval result '{result_id}' not found")
    if row["payload"] is None:
        raise APIError(
            500,
            "eval_result_unreadable",
            f"Eval result '{result_id}' cannot be read: its stored result is damaged",
        )

    return {**row["payload"], "id": row["id"], "suite_name": row["suite_name"]}


@router.get("/baselines")
async def get_eval_baselines(suite: str = Query(...)) -> dict[str, Any]:
    """Get current baselines for all cases in the named suite."""
    exec_store, _ = _get_stores()
    try:
        baselines = await exec_store.get_baselines(suite)
    finally:
        await exec_store.close()

    return {
        "suite": suite,
        "baselines": [
            {"case_id": case_id, "run_id": run_id}
            for case_id, run_id in baselines.items()
        ],
    }
