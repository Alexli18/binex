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
from binex.llm_runtime import load_litellm
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.api.errors import APIError
from binex.ui.api.events import event_bus
from binex.ui.run_tasks import RUN_STOP_TIMEOUT_SECONDS, run_tasks
from binex.workflow_spec.discovery import resolve_workflow_path

if TYPE_CHECKING:
    from binex.models.artifact import Artifact
    from binex.models.execution import RunSummary
    from binex.models.workflow import WorkflowSpec
    from binex.runtime.orchestrator import Orchestrator
    from binex.runtime.replay import PreparedRun

_ExecStore = InMemoryExecutionStore | SqliteExecutionStore
_ArtifactStore = InMemoryArtifactStore | FilesystemArtifactStore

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
    if workflow.exists():
        return workflow
    # The list offers the built-in examples when the folder has no workflows (#195)
    if example := resolve_workflow_path(path):
        return example
    raise APIError(
        404, "workflow_not_found", f"Workflow file '{path}' not found",
    )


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
    exec_store: _ExecStore, artifact_store: _ArtifactStore,
    *, agent_swaps: dict[str, str] | None = None,
) -> Orchestrator:
    """Orchestrator that publishes its events to the live page."""
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.plugins import PluginRegistry
    from binex.runtime.orchestrator import Orchestrator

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
        orch.dispatcher, spec, agent_swaps=agent_swaps, plugin_registry=plugin_registry,
        web_mode=True,
        event_callback=orch._event_callback,
    )
    return orch


async def _finish_if_running(store: _ExecStore, run_id: str, status: str) -> None:
    """Close a run its engine left "running" (stopped too early, or crashed)."""
    run = await store.get_run(run_id)
    if run is not None and run.status == "running":
        await store.update_run(
            run.model_copy(update={"status": status, "completed_at": datetime.now(UTC)}),
        )


async def _execute_in_background(
    orch: Orchestrator, store: _ExecStore, spec: WorkflowSpec, run_id: str,
    *, seeded: dict[str, list[Artifact]] | None = None, prior_cost: float = 0.0,
) -> None:
    """Run the workflow; whatever happens, end with a stored final status and
    exactly one terminal event."""
    event: dict[str, Any] = {"type": "run:completed"}
    try:
        try:
            summary = await orch.run_workflow(
                spec, run_id=run_id, seeded=seeded, prior_cost=prior_cost,
            )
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
    await load_litellm()
    run_id = f"run_{uuid4().hex[:12]}"
    try:
        spec = _load_spec(workflow, body.variables)
        errors = validate_workflow(spec)
        if errors:
            raise APIError(422, "validation_error", "; ".join(errors))
        exec_store, artifact_store = _get_stores()
        try:
            orch = _make_orchestrator(spec, run_id, exec_store, artifact_store)
        except BaseException:
            await exec_store.close()
            raise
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


def _file_variables(workflow: Path) -> list[str]:
    """Names of the variables in a workflow file, as it is now.

    From the file itself: variables inside prompt files are not substituted.
    """
    import yaml as _yaml

    from binex.runtime.user_vars import used_variables

    return used_variables(_yaml.safe_load(workflow.read_text()))


@router.get("/variables")
async def get_workflow_variables(workflow_path: str) -> JSONResponse:
    """Variables to ask for before ``POST /runs`` with this workflow (#193).

    Same shape as ``GET /runs/{id}/variables``; there is no earlier run, so every
    ``value`` is null.
    """
    workflow = _resolve_workflow(workflow_path)
    try:
        names = _file_variables(workflow)
    except Exception as exc:
        raise APIError(
            422, "invalid_workflow", f"Workflow file cannot be loaded: {exc}",
        ) from exc
    return JSONResponse({"variables": [{"name": name, "value": None} for name in names]})


class ReplayRequest(BaseModel):
    run_id: str
    from_step: str
    workflow_path: str
    agent_swaps: dict[str, str] = {}
    prompt_swaps: dict[str, str] = {}
    variables: dict[str, str] = {}
    allow_drift: bool = False


@router.post("/replay")
async def replay_run(body: ReplayRequest) -> JSONResponse:
    """Replay a run from a step, optionally with other agents or system prompts.

    Answers with the new run's id as soon as it has started, like ``POST /runs``.
    409 ``workflow_drift`` names the changed nodes in ``details.nodes``; the same
    request with ``allow_drift`` reuses their earlier output.
    """
    from binex.runtime.replay import ReplayEngine, WorkflowDriftError

    workflow = _resolve_workflow(body.workflow_path)
    run_id = f"run_{uuid4().hex[:12]}"
    await load_litellm()
    exec_store, artifact_store = _get_stores()
    try:
        engine = ReplayEngine(execution_store=exec_store, artifact_store=artifact_store)
        spec = await engine.restore_variables(
            body.run_id, _load_spec(workflow, body.variables), body.variables,
        )
        orch = _make_orchestrator(
            spec, run_id, exec_store, artifact_store, agent_swaps=body.agent_swaps,
        )
        prepared = await engine.prepare_replay(
            original_run_id=body.run_id,
            workflow=spec,
            from_step=body.from_step,
            agent_swaps=body.agent_swaps,
            prompt_swaps=body.prompt_swaps,
            allow_drift=body.allow_drift,
            run_id=run_id,
        )
    except WorkflowDriftError as exc:
        await exec_store.close()
        # A conflict, not a failure: the caller can retry with allow_drift.
        raise APIError(
            409, "workflow_drift", str(exc), details={"nodes": exc.drifted},
        ) from exc
    except Exception as exc:
        await _abandon(exec_store, run_id)
        logger.exception("Replay failed")
        raise APIError(422, "replay_failed", f"Replay failed: {exc}") from exc
    except BaseException:
        await _abandon(exec_store, run_id)
        raise
    return _start_prepared(orch, exec_store, prepared)


class ResumeRequest(BaseModel):
    from_node: str | None = None
    accept_running: bool = False  # the run is marked running, but its process is dead
    force: bool = False  # nodes of the run were removed from the workflow since
    variables: dict[str, str] = {}


@router.post("/{run_id}/resume")
async def resume_run(run_id: str, body: ResumeRequest | None = None) -> JSONResponse:
    """Continue an unfinished run in a new one, reusing the finished nodes (#183).

    Two refusals can be overridden: 409 ``run_still_running`` with
    ``accept_running`` (never for a run this server is executing) and 409
    ``topology_changed`` with ``force``.
    """
    from binex.runtime.resume import ResumeEngine, ResumeError

    body = body or ResumeRequest()
    parent = await _stored_run(run_id)
    if run_tasks.owns(run_id):
        raise APIError(
            409, "run_active", f"Run '{run_id}' is still running. Cancel it first.",
        )
    if parent.status == "running" and not body.accept_running:
        raise APIError(
            409, "run_still_running",
            f"Run '{run_id}' is marked as running; it may be active in another process.",
        )
    child_id = f"run_{uuid4().hex[:12]}"
    await load_litellm()
    exec_store, artifact_store = _get_stores()
    try:
        engine = ResumeEngine(execution_store=exec_store, artifact_store=artifact_store)
        if not parent.workflow_path:
            raise ResumeError(f"Run '{run_id}' has no recorded workflow file.")
        spec = await engine.restore_variables(
            run_id,
            _load_spec(_resolve_workflow(parent.workflow_path), body.variables),
            body.variables,
        )
        orch = _make_orchestrator(spec, child_id, exec_store, artifact_store)
        prepared = await engine.prepare_resume(
            run_id, from_node=body.from_node, force=body.force,
            accept_running=body.accept_running, spec=spec, child_id=child_id,
        )
    except ResumeError as exc:
        await exec_store.close()
        if exc.code == "topology_changed":
            raise APIError(
                409, exc.code, str(exc), details={"nodes": exc.removed},
            ) from exc
        raise APIError(422, "resume_refused", str(exc)) from exc
    except APIError:
        await exec_store.close()
        raise
    except Exception as exc:
        await _abandon(exec_store, child_id)
        logger.exception("Resume failed")
        raise APIError(422, "resume_failed", f"Resume failed: {exc}") from exc
    except BaseException:
        await _abandon(exec_store, child_id)
        raise
    return _start_prepared(orch, exec_store, prepared)


@router.get("/{run_id}/variables")
async def get_run_variables(run_id: str) -> JSONResponse:
    """Variables that the run's workflow file uses now, to run it again (#190).

    ``value`` is what this run was given, or null if that cannot be determined.
    """
    from binex.runtime.replay import ReplayEngine

    run = await _stored_run(run_id)
    if not run.workflow_path:
        raise APIError(422, "no_workflow", f"Run '{run_id}' has no recorded workflow file.")
    workflow = _resolve_workflow(run.workflow_path)
    exec_store, artifact_store = _get_stores()
    try:
        names = _file_variables(workflow)
        values: dict[str, str] = {}
        if names:
            engine = ReplayEngine(execution_store=exec_store, artifact_store=artifact_store)
            values = await engine.original_variables(run_id, _load_spec(workflow))
    except Exception as exc:
        raise APIError(
            422, "invalid_workflow", f"Workflow file cannot be loaded: {exc}",
        ) from exc
    finally:
        await exec_store.close()
    return JSONResponse({
        "variables": [{"name": name, "value": values.get(name)} for name in names],
    })


async def _abandon(store: _ExecStore, run_id: str) -> None:
    """Preparing a child run failed: do not leave it "running", close the store."""
    try:
        await _finish_if_running(store, run_id, "failed")
    finally:
        await store.close()


def _start_prepared(
    orch: Orchestrator, store: _ExecStore, prepared: PreparedRun,
) -> JSONResponse:
    run_tasks.start(prepared.run_id, _execute_in_background(
        orch, store, prepared.spec, prepared.run_id,
        seeded=prepared.seeded, prior_cost=prepared.prior_cost,
    ))
    return JSONResponse({
        "run_id": prepared.run_id,
        "status": "running",
        "cached_nodes": len(prepared.seeded),
        "warnings": prepared.warnings,
    }, status_code=201)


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
        return JSONResponse({
            **run.model_dump(mode="json"),
            # Executing in this server, so it can be cancelled here (#182, #183).
            "owned": run_tasks.owns(run_id),
        })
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
    await load_litellm()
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


@router.get("/{run_id}/previous")
async def get_previous_run(run_id: str) -> JSONResponse:
    """The run of the same workflow that started last before this one."""
    run = await _stored_run(run_id)
    exec_store, _ = _get_stores()
    try:
        earlier = [
            r for r in await exec_store.list_runs()
            if r.workflow_name == run.workflow_name and r.started_at < run.started_at
        ]
    finally:
        await exec_store.close()
    if not earlier:
        raise APIError(404, "no_previous_run", f"Run '{run_id}' is the first of its workflow")
    return JSONResponse({"run_id": max(earlier, key=lambda r: r.started_at).run_id})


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
