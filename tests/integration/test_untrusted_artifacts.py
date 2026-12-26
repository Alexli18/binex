"""A web page must not get its script, or a file of the computer, into the web UI by
way of a trace or an agent's output. Real servers and store."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from binex.agents.common.app import create_agent_app
from binex.artifacts import load_blob, make_binary_artifact
from binex.cli import get_stores
from binex.cli.main import cli
from binex.gateway.app import create_app as create_gateway_app
from binex.gateway.config import GatewayConfig
from binex.importers.collector import create_collector_app
from binex.models.execution import RunSummary
from binex.ui.server import create_app
from tests.integration.conftest import Serve

SCRIPT = "<script>alert(1)</script>"


@pytest.fixture(autouse=True)
def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)


def _trace(envelope: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": "a" * 32, "spanId": "b" * 16, "name": "x",
        "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": [
            {"key": "gen_ai.prompt", "value": {"stringValue": json.dumps(envelope)}},
        ],
    }]}]}]}


@pytest.mark.parametrize("target", ["itself", "secret"])
def test_an_imported_trace_cannot_name_a_file(serve: Serve, tmp_path: Path, target: str) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    own = tmp_path / "store" / "artifacts" / "otel-aaaaaaaaaaaa" / "x_input.json"
    (tmp_path / "trace.json").write_text(json.dumps(_trace({
        "kind": "binary", "mime": "text/html", "page": SCRIPT,
        "path": str(own if target == "itself" else secret),
    })))
    assert CliRunner().invoke(cli, ["import", "otel", "trace.json"]).exit_code == 0
    assert own.exists()

    url = f"{serve(create_app())}/api/v1/runs/otel-aaaaaaaaaaaa/artifacts/x_input/blob"
    response = httpx.get(url)
    assert response.status_code == 404
    assert SCRIPT not in response.text and "private" not in response.text


@pytest.mark.parametrize("sha", [None, "../secret.txt", "a" * 63, 5])
def test_an_envelope_needs_a_hash(tmp_path: Path, sha: Any) -> None:
    (tmp_path / "secret.txt").write_text("private")
    with pytest.raises(FileNotFoundError):
        load_blob({"kind": "binary", "sha256": sha, "path": str(tmp_path / "secret.txt")})


@pytest.mark.parametrize(("mime", "served"), [
    ("text/html", "application/octet-stream"),
    ("application/xhtml+xml", "application/octet-stream"),
    ("image/svg+xml", "image/svg+xml"),
    ("image/png", "image/png"),
])
def test_an_output_is_never_a_page_of_the_ui(serve: Serve, mime: str, served: str) -> None:
    async def store() -> str:
        execution, artifacts = get_stores()
        await execution.create_run(
            RunSummary(run_id="r", workflow_name="w", status="completed", total_nodes=1),
        )
        artifact = make_binary_artifact("r", "n", SCRIPT.encode(), mime)
        await artifacts.store(artifact)
        await execution.close()
        return artifact.id

    artifact_id = asyncio.run(store())
    response = httpx.get(f"{serve(create_app())}/api/v1/runs/r/artifacts/{artifact_id}/blob")
    assert response.content == SCRIPT.encode()
    assert response.headers["content-type"] == served
    assert response.headers["content-security-policy"].startswith("sandbox;")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert ("content-disposition" in response.headers) == (not mime.startswith("image/"))


@pytest.mark.parametrize("server", ["collector", "gateway", "agent"])
def test_servers_for_programs_refuse_web_pages(serve: Serve, server: str) -> None:
    async def nothing(*_: Any) -> list[Any]:
        return []

    agent = type("A", (), {"execute": nothing})()
    app, path = {
        "collector": lambda: (create_collector_app(*get_stores()), "/v1/traces"),
        "gateway": lambda: (create_gateway_app(GatewayConfig()), "/route"),
        "agent": lambda: (create_agent_app("planner", lambda: agent), "/execute"),
    }[server]()
    url = serve(app) + path
    body = json.dumps({"agent_uri": "a2a://none", "task_id": "t", "trace_id": "t"})
    # What <form enctype="text/plain"> sends, also under a rebound host name
    page = {"Content-Type": "text/plain", "Origin": "http://evil.example", "Host": "evil.example"}
    for headers in (page, {**page, "Origin": "null"}):
        assert httpx.post(url, content=body, headers=headers).status_code == 403
    program = httpx.post(url, content=body, headers={"Content-Type": "application/json"})
    assert program.status_code != 403
