"""Eval REST API endpoints."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

from binex.cli import get_stores
from binex.eval.baselines import BlessRefusedError, bless_run
from binex.eval.executions import (
    ExecutionNotFoundError,
    ExecutionUnreadableError,
    compare_executions,
)
from binex.eval.stats import SuiteMismatchError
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


@router.get("/compare")
async def compare_eval_executions(a: str = Query(...), b: str = Query(...)) -> dict[str, Any]:
    """Paired comparison of two executions of one suite (#179).

    ``a`` is the base and ``b`` is compared with it. The response is what
    ``binex eval compare <a> <b> --json`` prints.
    """
    exec_store, _ = _get_stores()
    try:
        return await compare_executions(exec_store, a, b)
    except ExecutionNotFoundError as exc:
        raise APIError(404, "eval_result_not_found", str(exc)) from exc
    except ExecutionUnreadableError as exc:
        raise APIError(422, "eval_result_unreadable", str(exc)) from exc
    except SuiteMismatchError as exc:
        raise APIError(422, "eval_suite_mismatch", str(exc)) from exc
    finally:
        await exec_store.close()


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


class BlessRequest(BaseModel):
    suite: str
    case_id: str
    run_id: str


@router.post("/baselines")
async def bless_baseline(req: BlessRequest) -> dict[str, Any]:
    """Make a run the baseline of its case, as ``binex eval bless --run`` does.

    There is no ``force`` here: a run of another suite or case is refused.
    """
    exec_store, _ = _get_stores()
    try:
        await bless_run(exec_store, req.suite, req.case_id, req.run_id)
    except BlessRefusedError as exc:
        raise APIError(422, "bless_refused", str(exc)) from exc
    finally:
        await exec_store.close()
    return {"suite": req.suite, "case_id": req.case_id, "run_id": req.run_id}


@router.get("/calibrations")
async def list_calibrations(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    """Saved judge calibration reports, newest first, in short (#180)."""
    exec_store, _ = _get_stores()
    try:
        rows = await exec_store.list_calibration_reports(limit=limit)
    finally:
        await exec_store.close()
    return {"calibrations": [
        {
            "id": row["id"],
            "name": row["name"],
            "executed_at": row["executed_at"],
            "readable": row["report"] is not None,
            **{
                key: (row["report"] or {}).get(key)
                for key in ("model", "split", "total", "decided", "agreement")
            },
        }
        for row in rows
    ]}


@router.get("/calibrations/{report_id}")
async def get_calibration(report_id: str) -> dict[str, Any]:
    """One report with the judged outputs.

    ``file_changed`` compares the calibration file with the one that was used;
    null when the file cannot be read any more.
    """
    exec_store, _ = _get_stores()
    try:
        row = await exec_store.get_calibration_report(report_id)
    finally:
        await exec_store.close()
    if row is None:
        raise APIError(
            404, "calibration_not_found", f"Calibration report '{report_id}' not found",
        )
    if row["report"] is None or row["items"] is None:
        raise APIError(
            500, "calibration_unreadable",
            f"Calibration report '{report_id}' cannot be read: the stored row is damaged",
        )
    return {
        **row["report"],
        "id": row["id"],
        "executed_at": row["executed_at"],
        "items": row["items"],
        "file_changed": await asyncio.to_thread(_file_changed, row["report"]),
    }


def _file_changed(report: dict[str, Any]) -> bool | None:
    from binex.eval.calibration import file_hash

    try:
        return bool(file_hash(Path(report["file"])) != report["file_hash"])
    except OSError:
        return None
