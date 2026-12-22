"""Runs started from the web UI over HTTP: background start, cancel, events (#182).

Real app, orchestrator and SQLite store. The only stub is the LLM call, which
blocks until the test lets it go, so a run can be cancelled in the middle.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.run_tasks import run_tasks
from binex.ui.server import create_app

LLM_FLOW = """\
name: flow
nodes:
  first:
    agent: local://echo
    inputs: {data: hi}
    outputs: [out]
  second:
    agent: llm://stub/model
    system_prompt: think
    depends_on: [first]
    outputs: [out]
  third:
    agent: local://echo
    depends_on: [second]
    outputs: [out]
"""
HUMAN_FLOW = """\
name: ask
nodes:
  question:
    agent: human://input
    system_prompt: What next?
    outputs: [answer]
  after:
    agent: local://echo
    depends_on: [question]
    outputs: [out]
"""


class BlockingLLM:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False

    async def __call__(self, **_: Any) -> Any:
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        message = SimpleNamespace(content="done", tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=None, model="stub/model",
        )


@pytest.fixture
async def llm(monkeypatch: pytest.MonkeyPatch) -> BlockingLLM:
    stub = BlockingLLM()
    monkeypatch.setattr("litellm.acompletion", stub)
    return stub


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    def stores() -> tuple[SqliteExecutionStore, FilesystemArtifactStore]:
        return (
            SqliteExecutionStore(str(tmp_path / "binex.db")),
            FilesystemArtifactStore(str(tmp_path / "artifacts")),
        )

    monkeypatch.setattr("binex.ui.api.runs._get_stores", stores)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await run_tasks.cancel_all(timeout=10)


async def _start(client: httpx.AsyncClient, tmp_path: Path, flow: str) -> str:
    path = tmp_path / "flow.yaml"
    path.write_text(flow)
    resp = await client.post("/api/v1/runs", json={"workflow_path": str(path)})
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "running"
    return resp.json()["run_id"]


async def _get(client: httpx.AsyncClient, run_id: str, what: str = "") -> dict[str, Any]:
    resp = await client.get(f"/api/v1/runs/{run_id}{what}")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _wait_until_finished(client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    async with asyncio.timeout(10):
        while run_tasks.owns(run_id):
            await asyncio.sleep(0.01)
    return await _get(client, run_id)


async def _events(client: httpx.AsyncClient, run_id: str) -> list[dict[str, Any]]:
    async with asyncio.timeout(10), client.stream("GET", f"/api/v1/runs/{run_id}/events") as resp:
        return [json.loads(ln[6:]) async for ln in resp.aiter_lines() if ln.startswith("data: ")]


async def test_run_returns_at_once_and_finishes_in_background(client, llm, tmp_path) -> None:
    run_id = await _start(client, tmp_path, LLM_FLOW)
    async with asyncio.timeout(10):
        await llm.started.wait()
    assert (await _get(client, run_id))["status"] == "running"
    llm.release.set()
    run = await _wait_until_finished(client, run_id)
    assert (run["status"], run["completed_nodes"]) == ("completed", 3)

    # The browser may connect after the end: it still gets the whole story.
    events = await _events(client, run_id)
    assert [e["type"] for e in events].count("node:completed") == 3
    assert events[-1]["type"] == "run:completed" and events[-1]["status"] == "completed"
    assert [e["id"] for e in events] == sorted({e["id"] for e in events})


async def test_cancel_stops_the_running_node_and_starts_no_other(client, llm, tmp_path) -> None:
    run_id = await _start(client, tmp_path, LLM_FLOW)
    async with asyncio.timeout(10):
        await llm.started.wait()
    listener = asyncio.create_task(_events(client, run_id))
    await asyncio.sleep(0)

    resp = await client.post(f"/api/v1/runs/{run_id}/cancel")
    assert (resp.status_code, resp.json()["status"]) == (200, "cancelled")
    assert llm.cancelled

    llm.release.set()
    await asyncio.sleep(0.05)
    run = await _get(client, run_id)
    assert (run["status"], run["completed_nodes"]) == ("cancelled", 1)
    assert run["completed_at"] is not None
    records = (await _get(client, run_id, "/records"))["records"]
    assert [r["task_id"] for r in records] == ["first"]
    events = await listener
    assert events[-1]["type"] == "run:cancelled"
    assert "third" not in {e.get("node_id") for e in events}

    again = await client.post(f"/api/v1/runs/{run_id}/cancel")
    assert again.status_code == 409


async def test_simultaneous_cancels_do_not_interrupt_the_cleanup(client, llm, tmp_path) -> None:
    run_id = await _start(client, tmp_path, LLM_FLOW)
    async with asyncio.timeout(10):
        await llm.started.wait()
    replies = await asyncio.gather(*(
        client.post(f"/api/v1/runs/{run_id}/cancel") for _ in range(3)
    ))
    assert {r.json().get("status") for r in replies if r.status_code == 200} == {"cancelled"}
    assert (await _get(client, run_id))["status"] == "cancelled"


async def test_cancel_closes_a_pending_human_prompt(client, tmp_path) -> None:
    run_id = await _start(client, tmp_path, HUMAN_FLOW)
    async with asyncio.timeout(10):
        while not (prompts := (await _get(client, run_id, "/prompts"))["prompts"]):
            await asyncio.sleep(0.01)

    resp = await client.post(f"/api/v1/runs/{run_id}/cancel")
    assert resp.json()["status"] == "cancelled"
    assert (await _get(client, run_id, "/prompts"))["prompts"] == []
    late = await client.post(
        f"/api/v1/runs/{run_id}/respond",
        json={"prompt_id": prompts[0]["prompt_id"], "action": "input", "text": "late"},
    )
    assert late.status_code == 404
    assert (await _get(client, run_id))["status"] == "cancelled"
    # A page opened now must not ask a question nobody waits for.
    assert "human:prompt_needed" not in {e["type"] for e in await _events(client, run_id)}


async def test_prompt_published_before_the_page_connected_is_delivered(client, tmp_path) -> None:
    run_id = await _start(client, tmp_path, HUMAN_FLOW)
    async with asyncio.timeout(10):
        while not (prompts := (await _get(client, run_id, "/prompts"))["prompts"]):
            await asyncio.sleep(0.01)
    listener = asyncio.create_task(_events(client, run_id))
    await asyncio.sleep(0.01)
    await client.post(
        f"/api/v1/runs/{run_id}/respond",
        json={"prompt_id": prompts[0]["prompt_id"], "action": "input", "text": "go"},
    )
    events = await listener
    assert "human:prompt_needed" in [e["type"] for e in events]
    assert events[-1]["status"] == "completed"


async def test_invalid_workflow_is_refused_and_creates_no_run(client, tmp_path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(LLM_FLOW.replace("[first]", "[missing]"))
    resp = await client.post("/api/v1/runs", json={"workflow_path": str(path)})
    assert resp.status_code == 422
    assert "missing" in resp.json()["error"]
    assert (await client.get("/api/v1/runs")).json()["runs"] == []


async def test_engine_crash_ends_the_run_as_failed(client, tmp_path, monkeypatch) -> None:
    async def crash(*_: Any, **__: Any) -> None:
        raise RuntimeError("engine broke")

    monkeypatch.setattr("binex.runtime.orchestrator.Orchestrator.run_workflow", crash)
    run_id = await _start(client, tmp_path, LLM_FLOW)
    assert (await _wait_until_finished(client, run_id))["status"] == "failed"
    assert (await _events(client, run_id))[-1]["error"] == "engine broke"


async def test_server_shutdown_stops_runs(client, llm, tmp_path) -> None:
    run_id = await _start(client, tmp_path, LLM_FLOW)
    async with asyncio.timeout(10):
        await llm.started.wait()
    app = create_app()
    async with app.router.lifespan_context(app):
        pass
    assert llm.cancelled
    assert (await _get(client, run_id))["status"] == "cancelled"
