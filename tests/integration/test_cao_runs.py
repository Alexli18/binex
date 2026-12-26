"""`binex run` against a CAO server over HTTP: settings per node, sessions (#272)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from fastapi import FastAPI, HTTPException

from binex.cli.main import cli
from tests.integration.conftest import Serve


class CaoServer:
    def __init__(self) -> None:
        self.sessions: set[str] = set()
        self.providers: list[str] = []
        self.messages: list[str] = []
        self.failures = 0  # how many POST /sessions fail first
        self.app = app = FastAPI()

        def terminal(provider: str) -> dict[str, str]:
            self.providers.append(provider)
            return {"id": f"t{len(self.providers)}"}

        @app.get("/health")
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        @app.post("/sessions")
        async def create(provider: str, session_name: str) -> dict[str, str]:
            if self.failures:
                self.failures -= 1
                raise HTTPException(500)
            self.sessions.add(f"cao-{session_name}")
            return terminal(provider)

        @app.post("/sessions/{name}/terminals")
        async def add(name: str) -> dict[str, str]:
            if name not in self.sessions:
                raise HTTPException(404)
            return terminal("second")

        @app.delete("/sessions/{name}")
        async def delete(name: str) -> dict[str, str]:
            self.sessions.remove(name)
            return {}

        @app.get("/terminals/{tid}")
        async def status(tid: str) -> dict[str, str]:
            return {"status": "completed"}

        @app.get("/terminals/{tid}/output")
        async def output(tid: str) -> dict[str, str]:
            return {"output": '{"answer": 42}'}

        @app.post("/terminals/{tid}/input")
        async def send(tid: str, message: str) -> dict[str, str]:
            self.messages.append(message)
            return {}

        @app.post("/terminals/{tid}/exit")
        async def leave(tid: str) -> dict[str, str]:
            return {}


@pytest.fixture
def cao(serve: Serve, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CaoServer:
    server = CaoServer()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dev.md").write_text("x")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setenv("BINEX_CAO_SERVER_URL", serve(server.app))
    monkeypatch.setenv("BINEX_CAO_AGENT_STORE", str(tmp_path))
    return server


def run(nodes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    for node in nodes.values():
        node.update(agent="cao://dev", outputs=["out"])
        node.setdefault("cao", {})["min_wait_seconds"] = 1
    Path("flow.yaml").write_text(yaml.safe_dump({"name": "flow", "nodes": nodes}))
    result = CliRunner().invoke(cli, ["run", "flow.yaml", "--json", "--var", "topic=sharks"])
    data: dict[str, Any] = json.loads(result.stdout[result.stdout.index("{"):])
    return data


def content(node: str) -> Any:
    [path] = Path("store").rglob(f"{node}_cao_output.json")
    return json.loads(path.read_text())["content"]


def test_each_node_has_its_own_settings(cao: CaoServer) -> None:
    run({
        "a": {"cao": {"output_format": "text"}},
        "b": {"cao": {"output_format": "json", "output_field": "$.answer"}, "depends_on": ["a"]},
    })
    assert content("a") == '{"answer": 42}'
    assert content("b") == 42


def test_the_session_is_deleted_after_a_successful_run(cao: CaoServer) -> None:
    data = run({"a": {}})
    assert data["status"] == "completed", data
    assert cao.providers
    assert cao.sessions == set()


def test_a_retry_creates_the_session_that_failed(cao: CaoServer) -> None:
    cao.failures = 1
    data = run({"a": {"retry_policy": {"max_retries": 2, "backoff": "fixed"}}})
    assert data["status"] == "completed", data


def test_inputs_reach_an_agent_with_a_prompt(cao: CaoServer) -> None:
    run({"a": {"system_prompt": "Write.", "inputs": {"topic": "${user.topic}"}}})
    assert cao.messages == ["Write.\n\nsharks"]
