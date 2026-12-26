"""A gateway that requires API keys, used by Binex itself, over real HTTP (#244)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner, Result
from fastapi import FastAPI, Request

from binex.cli.main import cli
from binex.gateway.app import create_app
from binex.gateway.config import load_gateway_config

Serve = Callable[[FastAPI], str]

KEY = "gw-s3cret"


class _Project:
    """A directory with a workflow and a gateway.yaml that requires a key."""

    def __init__(self, root: Path, serve: Serve) -> None:
        self.seen: list[dict[str, str]] = []
        agent = FastAPI()

        @agent.post("/execute")
        async def execute(request: Request) -> dict[str, Any]:
            self.seen.append(dict(request.headers))
            return {"artifacts": [{"type": "result", "content": "planned"}]}

        @agent.get("/health")
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        config = {
            "auth": {"type": "api_key", "keys": [{"name": "me", "key": KEY}]},
            "agents": [{"name": "p", "endpoint": serve(agent), "capabilities": ["plan"]}],
            "fallback": {"retry_count": 0},
        }
        self.config = root / "gateway.yaml"
        self.config.write_text(json.dumps(config))
        (root / "wf.yaml").write_text(json.dumps({
            "name": "wf", "nodes": {"n": {"agent": "a2a://plan", "outputs": ["o"]}},
        }))
        self._serve = serve

    def external_gateway(self) -> str:
        config = load_gateway_config(str(self.config))
        assert config is not None
        self.config.unlink()  # so that only --gateway can lead to a gateway
        return self._serve(create_app(config))


@pytest.fixture
def project(tmp_path: Path, serve: Serve, monkeypatch: pytest.MonkeyPatch) -> _Project:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    monkeypatch.delenv("BINEX_GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("BINEX_A2A_TOKENS", raising=False)
    return _Project(tmp_path, serve)


def _binex(*args: str) -> Result:
    return CliRunner().invoke(cli, list(args))


def test_embedded_gateway_needs_no_key(project: _Project) -> None:
    result = _binex("run", "wf.yaml")
    assert result.exit_code == 0, result.output
    assert len(project.seen) == 1


def test_run_sends_the_key_to_an_external_gateway(
    project: _Project, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_GATEWAY_API_KEY", KEY)
    result = _binex("run", "wf.yaml", "--gateway", project.external_gateway())
    assert result.exit_code == 0, result.output
    assert len(project.seen) == 1
    assert KEY not in str(project.seen)  # the agent does not get the gateway's key


@pytest.mark.parametrize(("key", "message"), [
    (None, "requires an API key: set BINEX_GATEWAY_API_KEY"),
    ("  ", "requires an API key: set BINEX_GATEWAY_API_KEY"),
    ("wr0ng", "rejected the API key in BINEX_GATEWAY_API_KEY"),
])
def test_refusal_names_the_variable(
    project: _Project, monkeypatch: pytest.MonkeyPatch, key: str | None, message: str,
) -> None:
    if key is not None:
        monkeypatch.setenv("BINEX_GATEWAY_API_KEY", key)
    url = project.external_gateway()
    for args in (("run", "wf.yaml", "--gateway", url), ("gateway", "agents", "--gateway", url)):
        result = _binex(*args)
        assert result.exit_code != 0
        assert message in result.output
        assert "wr0ng" not in result.output
    assert project.seen == []


def test_gateway_agents_sends_the_key(
    project: _Project, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BINEX_GATEWAY_API_KEY", KEY)
    result = _binex("gateway", "agents", "--json", "--gateway", project.external_gateway())
    assert result.exit_code == 0, result.output
    assert [a["name"] for a in json.loads(result.output)["agents"]] == ["p"]


def test_route_checks_the_key_before_it_reads_the_request(project: _Project) -> None:
    url = project.external_gateway()
    for headers in ({}, {"X-API-Key": "wr0ng"}):
        assert httpx.post(f"{url}/route", content=b"{", headers=headers).status_code == 401
    assert project.seen == []
