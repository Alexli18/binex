"""Nothing Binex starts is reachable from another host unless the user asks for it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

DOCKER = Path(__file__).resolve().parents[2] / "docker"
LOOPBACK = "127.0.0.1:"
OPT_IN = "${BINEX_BIND_ADDRESS:-127.0.0.1}:"
# May be opened with BINEX_BIND_ADDRESS. The model proxy holds the provider keys
# and, like Ollama and the registry, has no authentication: loopback only.
MAY_BE_OPENED = {"planner", "researcher", "validator", "summarizer", "binex"}


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.webui.yml"])
def test_compose_publishes_ports_on_loopback(name: str) -> None:
    services = yaml.safe_load((DOCKER / name).read_text())["services"]
    published = [(s, p) for s, spec in services.items() for p in spec.get("ports", [])]
    assert published
    for service, port in published:
        expected = OPT_IN if service in MAY_BE_OPENED else LOOPBACK
        assert str(port).startswith(expected), f"{service}: {port}"


def test_every_compose_file_is_checked() -> None:
    assert {p.name for p in DOCKER.glob("*compose*")} == {
        "docker-compose.yml", "docker-compose.webui.yml",
    }


def test_compose_agents_receive_the_token() -> None:
    services = yaml.safe_load((DOCKER / "docker-compose.yml").read_text())["services"]
    for agent in ("planner", "researcher", "validator", "summarizer"):
        assert "BINEX_AGENT_TOKEN=${BINEX_AGENT_TOKEN:-}" in services[agent]["environment"]
