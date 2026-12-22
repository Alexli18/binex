"""Runs API endpoints for Binex Web UI."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from binex.cli import get_stores
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.api.errors import APIError
from binex.ui.api.events import event_bus
from binex.ui.run_tasks import RUN_STOP_TIMEOUT_SECONDS, run_tasks

if TYPE_CHECKING:
    from binex.models.execution import RunSummary
    from binex.models.workflow import WorkflowSpec
    from binex.runtime.orchestrator import Orchestrator

_ExecStore = InMemoryExecutionStore | SqliteExecutionStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/runs", tags=["runs"])


def _get_stores() -> tuple[
    InMemoryExecutionStore | SqliteExecutionStore,
    InMemoryArtifactStore | FilesystemArtifactStore,
]:
    """Create default stores. Extracted for test patching."""
    return get_stores()


class CreateRunRequest(BaseModel):
    """Request body for creating a new run."""

    workflow_path: str
    variables: dict[str, str] = {}


def _normalize_spec_data(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize a parsed workflow dict so it passes WorkflowSpec validation.

    Fixes common issues produced by the visual editor without touching the
    YAML file on disk:

    - Missing ``outputs`` field (required by NodeSpec) -- defaults to ``["output"]``
    - ``inputs`` given as a bare string instead of a dict
    """
    nodes = data.get("nodes")
    if not isinstance(nodes, dict):
        return data
    for node_spec in nodes.values():
        if not isinstance(node_spec, dict):
            continue
        if "outputs" not in node_spec:
            node_spec["outputs"] = ["output"]
        inputs = node_spec.get("inputs")
        if isinstance(inputs, str):
            node_spec["inputs"] = {"input": inputs}
    return data


def _resolve_workflow(path: str) -> Path:
    """Absolute path of a workflow file, or a 404."""
    workflow = Path(path)
    if not workflow.is_absolute():
        workflow = Path.cwd() / workflow
    if not workflow.exists():
        raise APIError(
            404, "workflow_not_found", f"Workflow file '{path}' not found",
        )
    return workflow


def _load_spec(workflow: Path, variables: dict[str, str] | None = None) -> WorkflowSpec:
    """Parse a workflow file, normalized in memory -- the file is not changed."""
    import yaml as _yaml

    from binex.workflow_spec.loader import load_workflow_from_string

    text = workflow.read_text()
    raw_data = _yaml.safe_load(text)
    if isinstance(raw_data, dict) and "nodes" in raw_data:
        _normalize_spec_data(raw_data)
        # Re-serialize so load_workflow_from_string gets the normalized text
        text = _yaml.dump(raw_data, indent=2, default_flow_style=False, sort_keys=False)
    spec = load_workflow_from_string(
        text, fmt="yaml", user_vars=variables or None, base_dir=workflow.parent,
    )
    spec.source_path = str(workflow)
    return spec


def _make_orchestrator(
    spec: WorkflowSpec, run_id: str,
) -> tuple[Orchestrator, _ExecStore]:
    """Orchestrator on its own stores, publishing its events to the live page."""
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.plugins import PluginRegistry
    from binex.runtime.orchestrator import Orchestrator

    exec_store, artifact_store = _get_stores()

    async def _on_event(evt: dict[str, Any]) -> None:
        await event_bus.publish(evt.get("run_id", run_id), evt)

    orch = Orchestrator(
        artifact_store=artifact_store,
        execution_store=exec_store,
        stream=False,
        event_callback=_on_event,
        interactive=False,
    )
    plugin_registry = PluginRegistry()
    plugin_registry.discover()
    register_workflow_adapters(
        orch.dispatcher, spec, plugin_registry=plugin_registry,
        web_mode=True,
        event_callback=orch._event_callback,
    )
    return orch, exec_store


async def _finish_if_running(store: _ExecStore, run_id: str, status: str) -> None:
    """Close a run its engine left "running" (stopped too early, or crashed)."""
    run = await store.get_run(run_id)
    if run is not None and run.status == "running":
        await store.update_run(
            run.model_copy(update={"status": status, "completed_at": datetime.now(UTC)}),
        )


async def _execute_in_background(
    orch: Orchestrator, store: _ExecStore, spec: WorkflowSpec, run_id: str,
) -> None:
    """Run the workflow; whatever happens, end with a stored final status and
    exactly one terminal event."""
    event: dict[str, Any] = {"type": "run:completed"}
    try:
        try:
            summary = await orch.run_workflow(spec, run_id=run_id)
            event["status"] = summary.status
            if summary.status == "cancelled":  # `binex cancel` marked it meanwhile
                event["type"] = "run:cancelled"
        except asyncio.CancelledError:
            event = {"type": "run:cancelled", "status": "cancelled"}
            await _finish_if_running(store, run_id, "cancelled")
            raise
        except Exception as exc:
            logger.exception("Background workflow execution failed")
            event |= {"status": "failed", "error": str(exc)}
            await _finish_if_running(store, run_id, "failed")
    finally:
        event.setdefault("status", "failed")
        await event_bus.publish(run_id, {**event, "timestamp": _now_iso()})
        await store.close()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@router.post("", status_code=201)
async def create_run(body: CreateRunRequest) -> JSONResponse:
    """Start a workflow run in the background and return its id at once.

    A workflow that cannot be loaded or validated is refused with 422 before a
    run is created. Progress is available on ``/runs/{id}`` and
    ``/runs/{id}/events``; ``/runs/{id}/cancel`` stops the run.
    """
    from binex.git_info import capture_git_meta
    from binex.models.execution import RunSummary
    from binex.workflow_spec.validator import validate_workflow

    workflow = _resolve_workflow(body.workflow_path)
    run_id = f"run_{uuid4().hex[:12]}"
    try:
        spec = _load_spec(workflow, body.variables)
        errors = validate_workflow(spec)
        if errors:
            raise APIError(422, "validation_error", "; ".join(errors))
        orch, exec_store = _make_orchestrator(spec, run_id)
    except APIError:
        raise
    except Exception as exc:
        logger.exception("Workflow could not be started")
        raise APIError(
            422, "execution_failed", f"Workflow execution failed: {exc}",
        ) from exc

    # Create the record first, so the live page finds the run immediately.
    git_sha, git_dirty = await asyncio.to_thread(capture_git_meta, spec.source_path)
    try:
        await exec_store.create_run(RunSummary(
            run_id=run_id,
            workflow_name=spec.name,
            workflow_path=spec.source_path,
            status="running",
            total_nodes=len(spec.nodes),
            git_sha=git_sha,
            git_dirty=git_dirty,
        ))
    except BaseException:
        await exec_store.close()
        raise
    run_tasks.start(run_id, _execute_in_background(orch, exec_store, spec, run_id))
    return JSONResponse({"run_id": run_id, "status": "running"}, status_code=201)


class ReplayRequest(BaseModel):
    run_id: str
    from_step: str
    workflow_path: str
    agent_swaps: dict[str, str] = {}
    allow_drift: bool = False


@router.post("/replay")
async def replay_run(body: ReplayRequest) -> JSONResponse:
    """Replay a run from a specific step with optional agent swaps."""
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.plugins import PluginRegistry
    from binex.runtime.replay import ReplayEngine, WorkflowDriftError

    workflow = _resolve_workflow(body.workflow_path)
    exec_store, artifact_store = _get_stores()
    try:
        spec = _load_spec(workflow)

        engine = ReplayEngine(
            execution_store=exec_store, artifact_store=artifact_store,
        )
        plugin_registry = PluginRegistry()
        plugin_registry.discover()
        register_workflow_adapters(
            engine.dispatcher, spec,
            agent_swaps=body.agent_swaps,
            plugin_registry=plugin_registry,
        )
        summary = await engine.replay(
            original_run_id=body.run_id,
            workflow=spec,
            from_step=body.from_step,
            agent_swaps=body.agent_swaps,
            allow_drift=body.allow_drift,
        )
        return JSONResponse(
            {"run_id": summary.run_id, "status": summary.status},
            status_code=201,
        )
    except APIError:
        raise
    except WorkflowDriftError as exc:
        # A conflict, not a failure: the caller can retry with allow_drift.
        raise APIError(409, "workflow_drift", str(exc)) from exc
    except Exception as exc:
        logger.exception("Replay failed")
        raise APIError(
            422, "replay_failed", f"Replay failed: {exc}",
        ) from exc
    finally:
        await exec_store.close()


@router.get("")
async def list_runs() -> JSONResponse:
    """List all workflow runs."""
    exec_store, _ = _get_stores()
    try:
        runs = await exec_store.list_runs()
        return JSONResponse({"runs": [r.model_dump(mode="json") for r in runs]})
    finally:
        await exec_store.close()


@router.get("/{run_id}")
async def get_run(run_id: str) -> JSONResponse:
    """Get a single workflow run by ID."""
    exec_store, _ = _get_stores()
    try:
        run = await exec_store.get_run(run_id)
        if run is None:
            raise APIError(404, "run_not_found", f"Run '{run_id}' not found")
        return JSONResponse(run.model_dump(mode="json"))
    finally:
        await exec_store.close()


class ReplayCallBody(BaseModel):
    """Optional overrides for replaying a single captured LLM call (#74)."""

    model: str | None = None
    prompt: str | None = None
    mock_response: str | None = None


@router.post("/{run_id}/calls/{call_id}/replay")
async def replay_call_endpoint(
    run_id: str, call_id: str, body: ReplayCallBody | None = None,
) -> JSONResponse:
    """Replay one captured LLM call from an observed run (#74).

    Synchronous (a single call), returning the original vs. replay comparison —
    powers the per-call "Replay" button in the observed-run view.
    """
    from binex.replay_call import ReplayError, replay_call

    body = body or ReplayCallBody()
    try:
        result = await replay_call(
            run_id, call_id,
            model=body.model, prompt=body.prompt,
            mock_response=body.mock_response,
        )
    except ReplayError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)

    return JSONResponse({
        "run_id": result.run_id,
        "call_id": result.call_id,
        "original_model": result.original_model,
        "replay_model": result.replay_model,
        "original_response": result.original_response,
        "replay_response": result.replay_response,
        "changed": result.changed,
        "cost": result.cost,
        "tool_requests": [
            {"name": t.name, "arguments": t.arguments}
            for t in result.tool_requests
        ],
    })


@router.get("/{run_id}/files-changed")
async def get_files_changed(run_id: str) -> JSONResponse:
    """Per-node file changes from the run's git workspace, if it has one (#75)."""
    from binex.runtime.workspace import list_node_changes

    changes = list_node_changes(run_id)
    return JSONResponse({
        "run_id": run_id,
        "has_workspace": changes is not None,
        "nodes": changes or {},
    })


@router.get("/{run_id}/records")
async def get_records(run_id: str) -> JSONResponse:
    """Get execution records for a workflow run."""
    exec_store, _ = _get_stores()
    try:
        records = await exec_store.list_records(run_id)
        return JSONResponse({"records": [r.model_dump(mode="json") for r in records]})
    finally:
        await exec_store.close()


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: str) -> JSONResponse:
    """Stop a run that this server is executing (#182).

    Returns once the run has stopped. Refused with 409 for a run that has
    finished or that runs in another process, and its status is left alone.
    """
    run = await _stored_run(run_id)
    if not run_tasks.owns(run_id):
        if run.status != "running":
            raise APIError(
                409, "run_not_running",
                f"Run '{run_id}' is not running (status: {run.status})",
            )
        raise APIError(
            409, "run_not_owned",
            f"Run '{run_id}' was not started by this server, or the server has "
            "restarted since, so it cannot be stopped from here. If its process "
            f"is gone, 'binex cancel {run_id}' marks it as cancelled.",
        )
    if not await run_tasks.cancel(run_id, timeout=RUN_STOP_TIMEOUT_SECONDS):
        raise APIError(
            504, "cancel_timeout",
            f"Run '{run_id}' is still stopping; no new nodes will start.",
        )
    # Read it back: the run may have finished just before the request.
    run = await _stored_run(run_id)
    return JSONResponse({"run_id": run_id, "status": run.status})


async def _stored_run(run_id: str) -> RunSummary:
    exec_store, _ = _get_stores()
    try:
        run = await exec_store.get_run(run_id)
    finally:
        await exec_store.close()
    if run is None:
        raise APIError(404, "run_not_found", f"Run '{run_id}' not found")
    return run
