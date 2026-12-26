"""Artifacts API endpoint — includes binary-blob serving for previews (#76 UI)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from binex.artifacts.binary import is_binary_artifact, load_blob
from binex.cli import get_stores
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.stores.run_artifacts import RunArtifacts

router = APIRouter()


def _get_stores() -> tuple[
    InMemoryExecutionStore | SqliteExecutionStore,
    InMemoryArtifactStore | FilesystemArtifactStore,
]:
    """Create default stores. Extracted for test patching."""
    return get_stores()


def _untrusted_file(data: bytes, mime: str) -> Response:
    """A file made by an agent, which must not run as a page of this server."""
    headers = {
        "X-Content-Type-Options": "nosniff",
        # An SVG can hold scripts
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
    }
    if not re.fullmatch(r"(image|audio|video)/[a-z0-9.+-]+", mime.lower()):
        mime = "application/octet-stream"
        headers["Content-Disposition"] = "attachment"
    return Response(content=data, media_type=mime, headers=headers)


@router.get("/runs/{run_id}/artifacts")
async def get_artifacts(run_id: str) -> dict[str, Any]:
    """Return all artifacts for a given run.

    Binary artifacts (#76) carry a ``binary: true`` flag and a ``blob_url`` the
    UI can point an ``<img>`` / ``<audio>`` / download link at; their ``content``
    stays the envelope (mime/size/sha256), never the raw bytes.
    """
    exec_store, art_store = _get_stores()
    try:
        artifacts = await RunArtifacts(exec_store, art_store).of_run(run_id)
        result = []
        for art in artifacts:
            derived = art.lineage.derived_from if art.lineage.derived_from else None
            item: dict[str, Any] = {
                "id": art.id,
                "type": art.type,
                "content": art.content,
                "lineage": {
                    "produced_by": art.lineage.produced_by,
                    "step": 0,
                    "derived_from": derived,
                },
            }
            if is_binary_artifact(art):
                item["binary"] = True
                item["mime"] = art.content.get("mime")
                item["size"] = art.content.get("size")
                item["blob_url"] = (
                    f"/api/v1/runs/{run_id}/artifacts/{art.id}/blob"
                )
            result.append(item)
        return {"artifacts": result}
    finally:
        await exec_store.close()


@router.get("/runs/{run_id}/artifacts/{artifact_id}/blob")
async def get_artifact_blob(run_id: str, artifact_id: str) -> Response:
    """Serve a binary artifact's raw payload with its mime type (for previews)."""
    exec_store, art_store = _get_stores()
    try:
        art = await RunArtifacts(exec_store, art_store).find(run_id, artifact_id)
        if art is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        if not is_binary_artifact(art):
            raise HTTPException(status_code=400, detail="artifact is not binary")
        try:
            data = load_blob(art.content)
        except OSError as exc:
            raise HTTPException(status_code=404, detail="blob missing") from exc
        return _untrusted_file(data, str(art.content.get("mime") or ""))
    finally:
        await exec_store.close()
