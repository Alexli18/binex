"""The Gateway page's endpoints against a real gateway process (#250)."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import binex.ui.api.gateway as gateway_api
from binex.gateway.config import GatewayConfig
from binex.ui.server import create_app

KEY = "gw-s3cret"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_config(port: int, **extra: Any) -> None:
    Path("gateway.yaml").write_text(json.dumps({
        "port": port,
        "agents": [{
            "name": "writer", "endpoint": "http://127.0.0.1:9", "capabilities": ["write"],
        }],
        **extra,
    }))


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / ".binex"))
    monkeypatch.setattr(gateway_api, "_gateway_process", None)
    monkeypatch.setattr(gateway_api, "_gateway_target", None)
    client = TestClient(create_app())
    yield client
    client.post("/api/v1/gateway/stop")


def _status(client: TestClient) -> dict[str, Any]:
    return client.get("/api/v1/system/gateway").json()


@pytest.mark.parametrize("auth", [
    None, {"type": "api_key", "keys": [{"name": "me", "key": KEY}]},
])
def test_started_gateway_is_shown_with_its_agents(
    client: TestClient, auth: dict[str, Any] | None,
) -> None:
    port = _free_port()
    _write_config(port, auth=auth)
    assert _status(client)["status"] == "offline"

    started = client.post("/api/v1/gateway/start", json={})
    assert started.json()["status"] == "started", started.text
    again = client.post("/api/v1/gateway/start", json={}).json()
    assert again == {"status": "already_running", "pid": started.json()["pid"]}

    data = _status(client)
    assert data["status"] == "online", data
    assert str(port) in data["message"]
    (agent,) = data["agents"]
    assert agent.pop("status") in ("alive", "degraded", "down")
    assert agent == {"name": "writer", "url": "http://127.0.0.1:9", "skills": ["write"]}
    assert KEY not in json.dumps(data)

    assert client.post("/api/v1/gateway/stop").json()["status"] == "stopped"
    assert _status(client)["status"] == "offline"


def test_port_given_to_start_is_the_one_asked(client: TestClient) -> None:
    _write_config(_free_port())
    port = _free_port()
    assert client.post("/api/v1/gateway/start", json={"port": port}).status_code == 200
    data = _status(client)
    assert data["status"] == "online"
    assert str(port) in data["message"]


def test_start_on_a_taken_port_says_why_it_failed(client: TestClient) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        _write_config(port)
        reply = client.post("/api/v1/gateway/start", json={})
    assert reply.status_code == 409
    assert f"already listens on http://127.0.0.1:{port}" in reply.json()["error"]
    assert client.get("/api/v1/gateway/process-status").json()["running"] is False


def test_start_without_a_config_is_refused(client: TestClient) -> None:
    reply = client.post("/api/v1/gateway/start", json={})
    assert reply.status_code == 422
    assert "gateway.yaml" in reply.json()["error"]


@pytest.mark.parametrize(("text", "message"), [
    (json.dumps({"auth": {"keys": [{"name": "me", "key": KEY, "x": 1}, {"key": KEY}]}}),
     "auth.keys.1.name"),
    ("auth: {keys: [{name: me, key: '${BINEX_TEST_UNSET}'}]}", "BINEX_TEST_UNSET"),
    (f"key: [{KEY}", "Cannot read"),
])
def test_unusable_config_is_explained_without_its_values(
    client: TestClient, text: str, message: str,
) -> None:
    Path("gateway.yaml").write_text(text)
    status = _status(client)
    assert status["status"] == "error"
    start = client.post("/api/v1/gateway/start", json={})
    assert start.status_code == 422
    for shown in (status["message"], start.json()["error"]):
        assert message in shown
        assert KEY not in shown


def test_wrong_key_and_a_stranger_on_the_port(client: TestClient) -> None:
    port = _free_port()
    _write_config(port, auth={"keys": [{"name": "me", "key": KEY}]})
    client.post("/api/v1/gateway/start", json={})
    gateway_api._gateway_target = gateway_api.GatewayTarget(
        f"http://127.0.0.1:{port}", {"X-API-Key": "wr0ng"},
    )
    data = _status(client)
    assert (data["status"], data["agents"]) == ("error", [])
    assert "rejected the key" in data["message"]


@pytest.mark.parametrize(("host", "url"), [
    ("0.0.0.0", "http://127.0.0.1:8421"),
    ("::", "http://127.0.0.1:8421"),
    ("::1", "http://[::1]:8421"),
    ("10.0.0.5", "http://10.0.0.5:8421"),
])
def test_address_to_ask(host: str, url: str) -> None:
    assert gateway_api.GatewayTarget.of(GatewayConfig(host=host)).url == url
