"""The bearer token of the reference agents, over real HTTP (adapter and gateway included)."""

from __future__ import annotations

import importlib
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request

from binex.adapters.a2a import A2AAgentAdapter, A2AExternalGatewayAdapter
from binex.gateway import Gateway
from binex.gateway.app import create_app as create_gateway_app
from binex.gateway.config import AgentEntry, FallbackConfig, GatewayConfig
from binex.models.artifact import Artifact, Lineage
from binex.models.task import TaskNode

Serve = Callable[[FastAPI], str]


class _Agent:
    def __init__(self) -> None:
        self.calls = 0

    async def execute(
        self, task_id: str, run_id: str, input_artifacts: list[Artifact],
    ) -> list[Artifact]:
        self.calls += 1
        return [Artifact(
            id="a", run_id=run_id, type="result", content="done",
            lineage=Lineage(produced_by="agent", derived_from=[]),
        )]


@pytest.fixture
def serve() -> Iterator[Serve]:
    running: list[tuple[uvicorn.Server, threading.Thread]] = []

    def start(app: FastAPI) -> str:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"),
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        running.append((server, thread))
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.02)
        return f"http://127.0.0.1:{port}"

    yield start
    for server, _ in running:
        server.should_exit = True
    for _, thread in running:
        thread.join(timeout=10)


def _serve_agent(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, name: str = "planner",
) -> tuple[str, _Agent]:
    agent = _Agent()
    module = importlib.import_module(f"binex.agents.{name}.app")
    monkeypatch.setattr(module, "_agent", agent)
    return serve(module.app), agent


def _protected(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, name: str = "planner",
) -> tuple[str, _Agent]:
    monkeypatch.setenv("BINEX_AGENT_TOKEN", "s3cret")
    return _serve_agent(serve, monkeypatch, name)


def _task() -> TaskNode:
    return TaskNode(id="t", run_id="r", node_id="n", agent="a2a://x")


@pytest.mark.parametrize("name", ["planner", "researcher", "validator", "summarizer"])
@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"},
    {"Authorization": "Basic s3cret"}, {"Authorization": "Bearer"},
    {"Authorization": b"Bearer \xff"},
])
def test_request_without_the_token_does_not_reach_the_agent(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, headers: dict[str, Any], name: str,
) -> None:
    url, agent = _protected(serve, monkeypatch, name)
    for path in ("/execute", "/cancel"):
        reply = httpx.post(url + path, json={"artifacts": []}, headers=headers)
        assert reply.status_code == 401
        assert reply.headers["www-authenticate"] == "Bearer"
    assert agent.calls == 0
    assert httpx.get(f"{url}/health").status_code == 200


def test_request_with_the_token_is_run(
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, agent = _protected(serve, monkeypatch)
    reply = httpx.post(
        f"{url}/execute", json={"artifacts": []}, headers={"Authorization": "Bearer s3cret"},
    )
    assert (reply.status_code, agent.calls) == (200, 1)


@pytest.mark.parametrize("value", [None, "", "  "])
def test_no_token_configured_keeps_the_agent_open(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv("BINEX_AGENT_TOKEN", raising=False)
    else:
        monkeypatch.setenv("BINEX_AGENT_TOKEN", value)
    url, _ = _serve_agent(serve, monkeypatch)
    assert httpx.post(f"{url}/execute", json={}).status_code == 200


async def test_adapter_sends_the_token_of_its_endpoint(
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, agent = _protected(serve, monkeypatch)
    monkeypatch.setenv("BINEX_A2A_TOKENS", f"https://other.example=nope, {url}/=s3cret")
    adapter = A2AAgentAdapter(url)
    try:
        result = await adapter.execute(_task(), [], "trace")
        await adapter.cancel("t")
    finally:
        await adapter.close()
    assert result.artifacts[0].content == "done"
    assert agent.calls == 1


async def test_adapter_without_the_token_is_refused(
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, agent = _protected(serve, monkeypatch)
    monkeypatch.delenv("BINEX_A2A_TOKENS", raising=False)
    adapter = A2AAgentAdapter(url)
    try:
        with pytest.raises(httpx.HTTPStatusError, match="401"):
            await adapter.execute(_task(), [], "trace")
    finally:
        await adapter.close()
    assert agent.calls == 0


async def test_token_is_not_sent_to_another_agent(
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str | None] = []
    app = FastAPI()

    @app.post("/execute")
    async def execute(request: Request) -> dict[str, Any]:
        seen.append(request.headers.get("authorization"))
        return {"artifacts": []}

    stranger = serve(app)
    own, _ = _protected(serve, monkeypatch)
    monkeypatch.setenv("BINEX_A2A_TOKENS", f"{own}=s3cret")
    direct = A2AAgentAdapter(stranger)
    routed = A2AAgentAdapter(stranger, gateway=Gateway(None))
    try:
        await direct.execute(_task(), [], "trace")
        await routed.execute(_task(), [], "trace")
    finally:
        await direct.close()
        await routed.close()
    assert seen == [None, None]


async def test_gateways_send_the_token(
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url, agent = _protected(serve, monkeypatch)
    monkeypatch.setenv("BINEX_A2A_TOKENS", f"{url}=s3cret")
    config = GatewayConfig(
        agents=[AgentEntry(name="p", endpoint=url, capabilities=["plan"])],
        fallback=FallbackConfig(retry_count=0),
    )
    embedded = A2AAgentAdapter("plan", gateway=Gateway(config))
    external = A2AExternalGatewayAdapter(
        "plan", gateway_url=serve(create_gateway_app(config)),
    )
    try:
        for adapter in (embedded, external):
            result = await adapter.execute(_task(), [], "trace")
            assert result.artifacts[0].content == "done"
    finally:
        await embedded.close()
        await external.close()
    assert agent.calls == 2


@pytest.mark.parametrize("value", ["s3cret", "localhost:8001=s3cret", "http://h:8001="])
def test_malformed_token_list_is_refused_without_showing_it(
    monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv("BINEX_A2A_TOKENS", value)
    with pytest.raises(ValueError, match="BINEX_A2A_TOKENS") as error:
        A2AAgentAdapter("http://h:8001")
    assert "s3cret" not in str(error.value)
