"""Starting judge calibrations from the web UI (#201).

The order is that of ``binex eval calibrate``: estimate, confirmation, judging.
The confirmation carries the hash of the file that was estimated, so a file
edited in between is not judged at an unknown price.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from binex.cli import get_stores
from binex.eval.calibration import (
    CalibrationItem,
    CalibrationSet,
    estimate,
    file_hash,
    load_calibration_set,
)
from binex.llm_runtime import load_litellm
from binex.ui.api.errors import APIError
from binex.ui.calibration_jobs import calibration_jobs
from binex.workflow_spec.discovery import scan_yaml_files

router = APIRouter(prefix="/eval", tags=["eval"])


def _get_stores() -> Any:
    """Create default stores. Extracted for test patching."""
    return get_stores()


class CalibrationRequest(BaseModel):
    file: str
    split: Literal["dev", "test", "all"] = "dev"


class StartRequest(CalibrationRequest):
    file_hash: str


def _find_files() -> list[dict[str, Any]]:
    base = Path.cwd()
    files: list[dict[str, Any]] = []
    for rel in scan_yaml_files(base, ("judge", "items")):
        try:
            cal = load_calibration_set(base / rel)
        except (ValueError, OSError) as exc:
            files.append({"file": rel, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 — not YAML; the other files are still listed
            files.append({"file": rel, "error": f"cannot be read: {type(exc).__name__}"})
        else:
            files.append({
                "file": rel, "name": cal.name,
                "items": {split: len(cal.select(split)) for split in ("dev", "test")},
            })
    return files


@router.get("/calibration-files")
async def list_calibration_files() -> dict[str, Any]:
    """Calibration files in the directory of the server."""
    return {"files": await asyncio.to_thread(_find_files)}


def _load(req: CalibrationRequest) -> tuple[Path, str, CalibrationSet, list[CalibrationItem]]:
    base = Path.cwd().resolve()
    path = (base / req.file).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise APIError(
            404, "calibration_file_not_found", f"Calibration file '{req.file}' not found",
        )
    digest = file_hash(path)
    try:
        cal = load_calibration_set(path)
    except Exception as exc:
        raise APIError(422, "calibration_file_invalid", str(exc)) from exc
    items = cal.select(req.split)
    if not items:
        raise APIError(422, "calibration_split_empty", f"No items in split '{req.split}'")
    return path, digest, cal, items


@router.post("/calibration-estimate")
async def estimate_calibration(req: CalibrationRequest) -> dict[str, Any]:
    """What a calibration would cost; makes no judge call.

    ``cost`` is null for a model without a known price. ``min_minutes`` is there
    when the judge has an ``rpm`` limit.
    """
    _, digest, cal, items = await asyncio.to_thread(_load, req)
    await load_litellm()
    est = await asyncio.to_thread(estimate, cal, items)
    rpm = est["rpm"]
    return {
        **est,
        "file_hash": digest,
        "min_minutes": (est["calls"] - 1) / rpm if rpm else None,
    }


@router.get("/calibration-jobs")
async def list_calibration_jobs() -> dict[str, Any]:
    """Calibrations started here since the server started, newest first."""
    return {"jobs": [asdict(job) for job in calibration_jobs.newest_first()]}


@router.post("/calibration-jobs", status_code=202)
async def start_calibration(req: StartRequest) -> dict[str, Any]:
    """Start judging in the background. Spends tokens."""
    path, digest, cal, items = await asyncio.to_thread(_load, req)
    if digest != req.file_hash:
        raise APIError(
            409, "calibration_file_changed",
            f"'{req.file}' has changed since the estimate; look at the new estimate first",
        )
    await load_litellm()
    file = str(path.relative_to(Path.cwd().resolve()))
    # No await between the check and the start, so two clicks cannot both pass.
    if calibration_jobs.running(file, req.split):
        raise APIError(
            409, "calibration_running", f"'{file}' ({req.split}) is being judged already",
        )
    job = calibration_jobs.start(
        cal, items, file=file, path=path, split=req.split, digest=digest,
        open_store=lambda: _get_stores()[0],
    )
    return asdict(job)


@router.post("/calibration-jobs/{job_id}/stop")
async def stop_calibration(job_id: str) -> dict[str, Any]:
    """Make no new judge calls. The report on what is judged already is stored."""
    job = calibration_jobs.get(job_id)
    if job is None:
        raise APIError(404, "calibration_job_not_found", f"Calibration job '{job_id}' not found")
    calibration_jobs.stop(job)
    return asdict(job)
