"""Replay and resume over HTTP and the CLI (#183).

Real app, engine and SQLite store; only the LLM call is a stub, which records
the prompts it gets and fails on demand.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.models.execution import RunSummary
from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.run_tasks import run_tasks
from binex.ui.server import create_app

FLOW = """\
name: flow
nodes:
  first:
    agent: llm://stub/first
    system_prompt: "Collect facts about ${user.topic}"
    outputs: [out]
  second:
    agent: llm://stub/second
    system_prompt: "Summarize ${user.topic}"
    depends_on: [first]
    outputs: [out]
"""


class StubLLM:
    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []
        self.failing: set[str] = set()

    async def __call__(self, *, model: str, messages: list[dict[str, Any]], **_: Any) -> Any:
        self.prompts.append((model.split("/")[-1], messages[0]["content"]))
        if self.prompts[-1][0] in self.failing:
            raise ValueError("model refused")
        message = SimpleNamespace(content="done", tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=None, model=model,
        )


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> StubLLM:
    stub = StubLLM()
    monkeypatch.setattr("litellm.acompletion", stub)
    return stub


@pytest.fixture
def flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    path = tmp_path / "flow.yaml"
    path.write_text(FLOW)
    return path


def _store(tmp_path: Path) -> SqliteExecutionStore:
    return SqliteExecutionStore(str(tmp_path / ".binex" / "binex.db"))


@pytest.fixture
async def client(
    tmp_path: Path, flow: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    def stores() -> tuple[SqliteExecutionStore, FilesystemArtifactStore]:
        return _store(tmp_path), FilesystemArtifactStore(str(tmp_path / ".binex" / "artifacts"))

    (tmp_path / ".binex").mkdir(exist_ok=True)
    monkeypatch.setattr("binex.ui.api.runs._get_stores", stores)
    monkeypatch.setattr("binex.ui.api.debug._get_stores", stores)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c
    await run_tasks.cancel_all(timeout=10)


async def _finished(client: httpx.AsyncClient, resp: httpx.Response) -> dict[str, Any]:
    assert resp.status_code == 201, resp.text
    run_id = resp.json()["run_id"]
    async with asyncio.timeout(10):
        while run_tasks.owns(run_id):
            await asyncio.sleep(0.01)
    return (await client.get(f"/runs/{run_id}")).json()


async def _run(client: httpx.AsyncClient, flow: Path) -> dict[str, Any]:
    return await _finished(client, await client.post(
        "/runs", json={"workflow_path": str(flow), "variables": {"topic": "CATS"}},
    ))


def _replay(run_id: str, flow: Path, **extra: Any) -> dict[str, Any]:
    return {"run_id": run_id, "from_step": "second", "workflow_path": str(flow), **extra}


async def test_replay_uses_the_edited_prompt_and_the_original_variables(client, llm, flow):
    original = await _run(client, flow)
    llm.prompts.clear()

    plain = await _finished(client, await client.post(
        "/runs/replay", json=_replay(original["run_id"], flow),
    ))
    edited = await _finished(client, await client.post("/runs/replay", json=_replay(
        original["run_id"], flow, prompt_swaps={"second": "Criticize ${user.topic}"},
    )))

    assert llm.prompts == [("second", "Summarize CATS"), ("second", "Criticize CATS")]
    assert plain["status"] == edited["status"] == "completed"
    assert (edited["forked_from"], edited["forked_at_step"]) == (original["run_id"], "second")
    # The dialog starts from the prompt the run was really given
    debug = (await client.get(f"/runs/{edited['run_id']}/debug")).json()
    prompts = {n["node_id"]: n["system_prompt"] for n in debug["nodes"]}
    assert prompts == {"first": "Collect facts about CATS", "second": "Criticize CATS"}


async def test_variables_of_a_run_to_start_it_again(client, llm, flow, tmp_path):
    run_id = (await _run(client, flow))["run_id"]
    # Edited since: a new variable, and one in a prompt file, which is never filled in
    (tmp_path / "p.md").write_text("Use ${user.in_file}")
    flow.write_text(
        FLOW.replace("Summarize", "In ${user.lang}, summarize") + "  third:\n"
        '    agent: llm://stub/third\n    system_prompt: "file://p.md"\n    outputs: [out]\n',
    )
    resp = await client.get(f"/runs/{run_id}/variables")
    assert resp.json() == {"variables": [
        {"name": "topic", "value": "CATS"}, {"name": "lang", "value": None},
    ]}

    flow.write_text("nodes: [")
    resp = await client.get(f"/runs/{run_id}/variables")
    assert (resp.status_code, resp.json()["error_code"]) == (422, "invalid_workflow")
    flow.unlink()
    assert (await client.get(f"/runs/{run_id}/variables")).status_code == 404
    assert (await client.get("/runs/nope/variables")).status_code == 404


async def test_variables_of_a_workflow_before_its_first_run(client, flow):
    async def ask(path: Path) -> httpx.Response:
        return await client.get("/runs/variables", params={"workflow_path": str(path)})

    assert (await ask(flow)).json() == {"variables": [{"name": "topic", "value": None}]}
    flow.write_text(FLOW.replace("${user.topic}", "cats"))
    assert (await ask(flow)).json() == {"variables": []}
    flow.write_text("nodes: [")
    resp = await ask(flow)
    assert (resp.status_code, resp.json()["error_code"]) == (422, "invalid_workflow")
    flow.unlink()
    assert (await ask(flow)).status_code == 404


async def test_a_listed_example_can_be_started(client, llm, tmp_path, monkeypatch):
    """#195: in a folder without workflows the list offers the built-in examples."""
    (tmp_path / "empty").mkdir()
    monkeypatch.chdir(tmp_path / "empty")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    listed = (await client.get("/workflows")).json()["workflows"]
    assert "examples/simple.yaml" in listed
    asked = await client.get("/runs/variables", params={"workflow_path": "examples/simple.yaml"})
    given = {v["name"]: "x" for v in asked.json()["variables"]}
    run = await _finished(client, await client.post(
        "/runs", json={"workflow_path": "examples/simple.yaml", "variables": given},
    ))
    assert run["status"] == "completed"
    resp = await client.post("/runs", json={"workflow_path": "examples/../pyproject.toml"})
    assert resp.status_code == 404


@pytest.mark.parametrize("node", ["first", "nowhere"])
async def test_a_prompt_that_would_not_be_used_is_refused(client, llm, flow, node):
    original = await _run(client, flow)
    resp = await client.post(
        "/runs/replay", json=_replay(original["run_id"], flow, prompt_swaps={node: "x"}),
    )
    assert resp.status_code == 422
    assert f"'{node}'" in resp.json()["error"]
    assert len((await client.get("/runs")).json()["runs"]) == 1


async def test_drift_names_the_node_and_can_be_accepted(client, llm, flow):
    original = await _run(client, flow)
    flow.write_text(FLOW.replace("Collect facts about", "List facts about"))
    llm.prompts.clear()

    resp = await client.post("/runs/replay", json=_replay(original["run_id"], flow))
    assert (resp.status_code, resp.json()["error_code"]) == (409, "workflow_drift")
    assert resp.json()["details"] == {"nodes": ["first"]}

    run = await _finished(client, await client.post(
        "/runs/replay", json=_replay(original["run_id"], flow, allow_drift=True),
    ))
    assert run["status"] == "completed"
    assert llm.prompts == [("second", "Summarize CATS")]


async def test_resume_does_not_run_finished_nodes_again(client, llm, flow):
    llm.failing = {"second"}
    failed = await _run(client, flow)
    assert failed["status"] == "failed"
    llm.failing.clear()
    llm.prompts.clear()

    resp = await client.post(f"/runs/{failed['run_id']}/resume")
    run = await _finished(client, resp)
    assert llm.prompts == [("second", "Summarize CATS")]
    assert (run["status"], run["completed_nodes"]) == ("completed", 2)
    assert run["resumed_from"] == failed["run_id"]
    assert (resp.json()["cached_nodes"], resp.json()["warnings"]) == (1, [])

    done = await client.post(f"/runs/{run['run_id']}/resume")
    assert (done.status_code, done.json()["error_code"]) == (422, "resume_refused")
    assert "already completed" in done.json()["error"]


async def test_resume_says_when_a_node_runs_with_another_definition(client, llm, flow):
    llm.failing = {"second"}
    original = await _run(client, flow)
    replayed = await _finished(client, await client.post("/runs/replay", json=_replay(
        original["run_id"], flow, prompt_swaps={"second": "Criticize"},
    )))
    llm.failing.clear()
    resp = await client.post(f"/runs/{replayed['run_id']}/resume")
    await _finished(client, resp)
    assert llm.prompts[-1] == ("second", "Summarize CATS")
    assert "'second' differs" in resp.json()["warnings"][0]


async def test_resume_of_a_run_marked_running_needs_confirmation(client, llm, flow, tmp_path):
    llm.failing = {"second"}
    run_id = (await _run(client, flow))["run_id"]
    store = _store(tmp_path)
    try:
        run = await store.get_run(run_id)
        await store.update_run(run.model_copy(update={"status": "running"}))
    finally:
        await store.close()
    assert (await client.get(f"/runs/{run_id}")).json()["owned"] is False
    llm.failing.clear()

    resp = await client.post(f"/runs/{run_id}/resume", json={"force": True})
    assert (resp.status_code, resp.json()["error_code"]) == (409, "run_still_running")

    # Confirming that does not also confirm a changed set of nodes
    flow.write_text(FLOW.replace("first", "begin"))
    resp = await client.post(f"/runs/{run_id}/resume", json={"accept_running": True})
    assert (resp.status_code, resp.json()["error_code"]) == (409, "topology_changed")
    assert resp.json()["details"] == {"nodes": ["first"]}

    flow.write_text(FLOW)
    resp = await client.post(f"/runs/{run_id}/resume", json={"accept_running": True})
    assert (await _finished(client, resp))["status"] == "completed"


async def test_a_run_of_this_server_is_never_resumed_while_it_runs(
    client, flow, monkeypatch,
):
    release = asyncio.Event()

    async def block(**_: Any) -> Any:
        await release.wait()

    monkeypatch.setattr("litellm.acompletion", block)
    resp = await client.post("/runs", json={"workflow_path": str(flow)})
    run_id = resp.json()["run_id"]
    assert (await client.get(f"/runs/{run_id}")).json()["owned"] is True
    resp = await client.post(
        f"/runs/{run_id}/resume", json={"accept_running": True, "force": True},
    )
    assert (resp.status_code, resp.json()["error_code"]) == (409, "run_active")


async def test_imported_run_is_refused(client, flow, tmp_path):
    store = _store(tmp_path)
    try:
        await store.create_run(RunSummary(
            run_id="imp", workflow_name="x", status="failed", total_nodes=1,
            source="otel-import", workflow_path=str(flow),
        ))
    finally:
        await store.close()
    for resp in (
        await client.post("/runs/imp/resume"),
        await client.post("/runs/replay", json=_replay("imp", flow)),
    ):
        assert resp.status_code == 422
        assert "imported from an external trace" in resp.json()["error"]
    assert (await client.get("/runs/imp")).json()["status"] == "failed"


def test_cli_replay_and_resume_keep_the_variables(llm, flow, tmp_path):
    def binex(*args: str) -> Any:
        return CliRunner().invoke(cli, list(args))

    def latest() -> str:
        async def read() -> str:
            store = _store(tmp_path)
            try:
                runs = await store.list_runs()
                return max(runs, key=lambda r: r.started_at).run_id
            finally:
                await store.close()

        return asyncio.run(read())

    llm.failing = {"second"}
    binex("run", str(flow), "--var", "topic=CATS", "--no-stream")
    failed = latest()
    llm.failing.clear()
    llm.prompts.clear()

    done = binex("resume", failed)
    assert done.exit_code == 0, done.output
    assert binex("replay", failed, "--from", "second").exit_code == 0
    assert llm.prompts == [("second", "Summarize CATS")] * 2

    # The text around the variable changed: its value is no longer known
    flow.write_text(FLOW.replace("Summarize", "Criticize").replace("Collect", "List"))
    llm.prompts.clear()
    refused = binex("replay", failed, "--from", "first")
    assert refused.exit_code == 1
    assert "--var topic=..." in refused.output
    given = binex("replay", failed, "--from", "first", "--var", "topic=DOGS")
    assert given.exit_code == 0, given.output
    assert llm.prompts == [("first", "List facts about DOGS"), ("second", "Criticize DOGS")]
