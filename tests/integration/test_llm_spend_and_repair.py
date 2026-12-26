"""What a failed attempt has cost, and repair of streamed output (#274).
Real CLI and LiteLLM against a local HTTP server."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from binex.cli.main import cli
from tests.integration.openai_server import OpenAIServer

PRICE = 5 * 2.5e-6 + 5 * 10e-6  # one reply of gpt-4o with 5 + 5 tokens
SCHEMA = {"type": "object", "required": ["x"]}
CALL = {"tool_calls": [{
    "id": "c1", "type": "function", "function": {"name": "nap", "arguments": "{}"},
}]}


@pytest.fixture
def server() -> Iterator[OpenAIServer]:
    server = OpenAIServer(model="gpt-4o")
    yield server
    server._http.shutdown()
    server._http.server_close()


@pytest.fixture(autouse=True)
def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)


def run(server: OpenAIServer, *args: str, **node: Any) -> tuple[str, float]:
    """Status of the run and what its cost records add up to."""
    config = {"api_base": f"{server.url}/v1", "api_key": "k"}
    Path("flow.yaml").write_text(yaml.safe_dump({"name": "flow", "nodes": {"a": {
        "agent": "llm://openai/gpt-4o", "system_prompt": "hi", "outputs": ["out"],
        "config": config, **node,
    }}}))
    CliRunner().invoke(cli, ["run", "flow.yaml", *args])
    with sqlite3.connect("store/binex.db") as db:
        [(status, total)] = db.execute("SELECT status, total_cost FROM runs").fetchall()
        [(recorded,)] = db.execute("SELECT sum(cost) FROM cost_records").fetchall()
    assert total == pytest.approx(recorded or 0)
    return status, total


@pytest.mark.parametrize("limit", [
    {"deadline_ms": 1500}, {"deadline_ms": 1500, "heartbeat_timeout_ms": 60_000},
])
def test_deadline_during_a_tool_call(server: OpenAIServer, limit: dict[str, int]) -> None:
    Path("slow.py").write_text(
        "import asyncio\n\nasync def nap() -> str:\n    await asyncio.sleep(30)\n    return ''\n",
    )
    server.reply = lambda n, body: CALL
    status, cost = run(server, "--no-stream", tools=["python://slow.nap"], **limit)
    assert status == "failed"
    assert len(server.bodies) == 1
    assert cost == pytest.approx(PRICE)


def test_repair_request_that_fails(server: OpenAIServer) -> None:
    server.reply = lambda n, body: ("not json", "stop") if n == 1 else 400
    status, cost = run(server, output_schema=SCHEMA, repair={"max_attempts": 2})
    assert status == "failed"
    assert cost == pytest.approx(PRICE)


@pytest.mark.parametrize("stream", ["--stream", "--no-stream"])
def test_streamed_output_is_repaired(server: OpenAIServer, stream: str) -> None:
    server.reply = lambda n, body: ("not json" if n == 1 else '{"x": 1}', "stop")
    status, cost = run(server, stream, output_schema=SCHEMA, repair={"max_attempts": 2})
    assert status == "completed"
    assert bool(server.bodies[0].get("stream")) == (stream == "--stream")
    assert len(server.bodies) == 2
    assert cost == pytest.approx(2 * PRICE)
    [artifact] = [json.loads(p.read_text()) for p in Path("store/artifacts").rglob("*.json")]
    assert json.loads(artifact["content"]) == {"x": 1}
