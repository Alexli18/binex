"""Data of single pages of the web UI: real app, real stores."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from binex.cli import get_stores
from binex.cli.main import cli
from binex.scheduler.models import HistoryEntry, SchedulerState
from binex.scheduler.state import save_state
from binex.ui import server as ui_server
from binex.workflow_spec.discovery import get_examples_dir

ROOT = Path(__file__).parents[2]
FLOW = """\
version: 1
name: flow
nodes:
  a: {agent: "local://echo", outputs: [out]}
  b: {agent: "local://echo", inputs: {x: "${a.out}"}, outputs: [out], depends_on: [a]}
"""


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("the app")
    monkeypatch.setattr(ui_server, "STATIC_DIR", static)
    Path("flow.yaml").write_text(FLOW)
    return TestClient(ui_server.create_app(), raise_server_exceptions=False)


def _binex(*args: str) -> None:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output


def _run_ids() -> list[str]:
    async def read() -> list[str]:
        store, _ = get_stores()
        try:
            return [r.run_id for r in sorted(await store.list_runs(), key=lambda r: r.started_at)]
        finally:
            await store.close()
    return asyncio.run(read())


def test_lineage_of_a_replay_has_the_reused_output(client: TestClient) -> None:
    _binex("run", "flow.yaml")
    _binex("replay", "latest", "--from", "b", "--workflow", "flow.yaml")
    data = client.get(f"/api/v1/runs/{_run_ids()[-1]}/lineage").json()
    nodes = {n["id"] for n in data["nodes"]}
    assert {n["produced_by"] for n in data["nodes"]} == {"a", "b"}
    assert data["edges"]
    assert all({e["source"], e["target"]} <= nodes for e in data["edges"])


def test_previous_run_is_the_last_one_of_the_same_workflow(client: TestClient) -> None:
    Path("other.yaml").write_text(FLOW.replace("name: flow", "name: other"))
    for file in ("flow.yaml", "flow.yaml", "other.yaml", "flow.yaml"):
        _binex("run", file)
    first, second, other, last = _run_ids()
    assert client.get(f"/api/v1/runs/{last}/previous").json() == {"run_id": second}
    assert client.get(f"/api/v1/runs/{second}/previous").json() == {"run_id": first}
    assert client.get(f"/api/v1/runs/{other}/previous").status_code == 404


def test_scheduler_status_has_what_the_page_shows(client: TestClient) -> None:
    Path("daily.yaml").write_text('name: daily\nschedule: "0 9 * * *"\nnodes: {}\n')
    Path("node_modules/pkg").mkdir(parents=True)
    Path("node_modules/pkg/x.yaml").write_text('name: x\nschedule: "0 9 * * *"\n')
    now = datetime.now(UTC)
    save_state(SchedulerState(history=[
        HistoryEntry(workflow="daily", timestamp=now - timedelta(days=2), status="failed", cost=9),
        HistoryEntry(workflow="daily", timestamp=now, run_id="r1", status="completed",
                     duration_s=1.5, cost=0.5),
        HistoryEntry(workflow="daily", timestamp=now, status="skipped", reason="busy"),
    ]))
    data = client.get("/api/v1/scheduler/status").json()
    (daily,) = data["workflows"]
    assert (daily["last_status"], daily["last_run"]) == ("completed", now.isoformat())
    assert [e["status"] for e in data["history"]] == ["skipped", "completed", "failed"]
    assert data["history"][1]["duration_s"] == 1.5
    assert data["stats"] == {
        "active_workflows": 1, "runs_today": 1, "skipped_today": 1, "cost_today": 0.5,
    }


def test_files_that_cannot_be_read_or_written_say_so(client: TestClient) -> None:
    Path("latin.yaml").write_bytes("name: caf\u00e9".encode("latin-1"))
    reply = client.get("/api/v1/workflows/latin.yaml")
    assert (reply.status_code, reply.json()["error_code"]) == (422, "not_utf8")
    Path("folder.yaml").mkdir()
    reply = client.put("/api/v1/workflows/folder.yaml", json={"content": "x"})
    assert (reply.status_code, reply.json()["error_code"]) == (422, "not_writable")


def test_the_path_that_a_run_of_an_example_stores_can_be_opened(client: TestClient) -> None:
    examples = get_examples_dir()
    assert examples is not None
    path = next(examples.glob("*.yaml"))
    assert client.get(f"/api/v1/workflows/{path}").json()["content"] == path.read_text()


def test_an_unknown_endpoint_is_not_answered_with_the_page(client: TestClient) -> None:
    assert client.get("/api/v1/nothing").status_code == 404
    assert client.get("/runs/x").text == "the app"


@pytest.mark.parametrize("nodes, status", [
    ('{a: {agent: "llm://gpt-4o", config: {max_tokens: null}}}', 200),
    ("{a: {agent: null}}", 200), ("[a]", 422),
])
def test_estimate_of_an_unfinished_workflow(client: TestClient, nodes: str, status: int) -> None:
    reply = client.post("/api/v1/costs/estimate", json={"yaml_content": f"nodes: {nodes}"})
    assert reply.status_code == status


def test_the_blank_template_sends_its_prompts(client: TestClient) -> None:
    from binex.workflow_spec.loader import load_workflow_from_string
    from binex.workflow_spec.validator import validate_workflow

    source = (ROOT / "ui/src/pages/Scaffold.tsx").read_text()
    match = re.search(r"const BLANK_YAML = `(.*?)`;", source, re.DOTALL)
    assert match
    spec = load_workflow_from_string(match[1].replace("\\$", "$"), fmt="yaml")
    assert validate_workflow(spec) == []
    assert all(node.system_prompt for node in spec.nodes.values())
