"""What an a2a:// node sends to its agent, directly and through a gateway (#267).
Real CLI, real HTTP."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from fastapi import FastAPI

from binex.agents.common.app import create_agent_app
from binex.agents.planner.agent import PlannerAgent
from binex.cli.main import cli
from binex.gateway.app import create_app
from binex.gateway.config import AgentEntry, FallbackConfig, GatewayConfig
from tests.integration.conftest import Serve


class Agent:
    """An agent that keeps what it received; answers after *delay* seconds."""

    def __init__(self, delay: float = 0) -> None:
        self.requests: list[dict[str, Any]] = []
        self.app = FastAPI()

        @self.app.get("/health")
        async def health() -> dict[str, str]:
            return {"status": "healthy"}

        @self.app.post("/execute")
        async def execute(payload: dict[str, Any]) -> dict[str, Any]:
            self.requests.append(payload)
            await asyncio.sleep(delay)
            return {"artifacts": [{"id": "x", "type": "text", "content": "done"}]}


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(node: dict[str, Any], *args: str, before: dict[str, Any] | None = None) -> str:
    nodes = {"plan": {"outputs": ["out"], **node}}
    if before:
        nodes = {"first": {"outputs": ["out"], **before}, **nodes}
        nodes["plan"]["depends_on"] = ["first"]
    Path("flow.yaml").write_text(yaml.safe_dump({"name": "flow", "nodes": nodes}))
    result = CliRunner().invoke(cli, ["run", "flow.yaml", "--var", "query=sharks", *args])
    return re.sub(r"\s+", " ", result.output)


def gateway(serve: Serve, endpoint: str, retries: int = 0) -> str:
    return serve(create_app(GatewayConfig(
        agents=[AgentEntry(name="one", endpoint=endpoint, capabilities=["planning"])],
        fallback=FallbackConfig(retry_count=retries, retry_base_delay_ms=1),
    )))


NODE = {"system_prompt": "Plan it", "inputs": {"query": "${user.query}"}}


@pytest.mark.parametrize("way", ["direct", "gateway.yaml", "--gateway"])
def test_the_agent_gets_the_whole_node(serve: Serve, project: Path, way: str) -> None:
    agent = Agent()
    url = serve(agent.app)
    target, args = f"a2a://{url}", []
    if way != "direct":
        target = "a2a://planning"
    if way == "gateway.yaml":
        (project / "gateway.yaml").write_text(yaml.safe_dump({"agents": [
            {"name": "one", "endpoint": f"{url}/", "capabilities": ["planning"]},
        ]}))
    if way == "--gateway":
        args = ["--gateway", gateway(serve, f"{url}/")]

    inputs = {**NODE["inputs"], "from": "${first.out}"}
    output = run(
        {**NODE, "agent": target, "inputs": inputs}, *args, before={"agent": "local://echo"},
    )

    assert "completed" in output, output
    [request] = agent.requests
    assert request["skill"] == "plan"
    assert request["system_prompt"] == "Plan it"
    upstream, own = request["artifacts"]
    assert upstream["type"] == "result"
    assert (own["type"], own["content"]) == ("inputs", {"query": "sharks"})


def test_the_shipped_planner_gets_the_query(serve: Serve) -> None:
    asked: list[str] = []

    class Client:
        async def complete_json(self, prompt: str, system: str) -> str:
            asked.append(prompt)
            return '["a"]'

    planner = PlannerAgent(client=Client())  # type: ignore[arg-type]
    url = serve(create_agent_app("planner", lambda: planner))
    output = run({**NODE, "agent": f"a2a://{url}"})
    assert "completed" in output, output
    assert asked == ["Research query: sharks"]


@pytest.mark.parametrize("through_gateway", [False, True])
def test_address_without_a_scheme(serve: Serve, through_gateway: bool) -> None:
    """The form in examples/a2a-multi-agent.yaml."""
    agent = Agent()
    address = serve(agent.app).removeprefix("http://")
    args = ["--gateway", gateway(serve, "http://127.0.0.1:1")] if through_gateway else []
    output = run({**NODE, "agent": f"a2a://{address}"}, *args)
    assert "completed" in output, output
    assert len(agent.requests) == 1


def test_a_capability_without_a_gateway_is_explained() -> None:
    output = run({**NODE, "agent": "a2a://planning"})
    assert "needs a gateway" in output


@pytest.mark.parametrize("through_gateway", [False, True])
def test_a_timeout_says_what_to_raise(serve: Serve, through_gateway: bool) -> None:
    url = serve(Agent(delay=1).app)
    args = ["--gateway", gateway(serve, url)] if through_gateway else []
    target = "a2a://planning" if through_gateway else f"a2a://{url}"
    output = run({**NODE, "agent": target, "routing": {"timeout_ms": 200}}, *args)
    assert "no answer within 0.2 s" in output
    assert "routing.timeout_ms" in output


@pytest.mark.parametrize("limit", [{"deadline_ms": 8000}, {"routing": {"timeout_ms": 8000}}])
@pytest.mark.parametrize("through_gateway", [False, True])
def test_the_limit_can_be_raised(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, limit: dict[str, Any], through_gateway: bool,
) -> None:
    monkeypatch.setattr("binex.gateway.fallback.DEFAULT_TIMEOUT_S", 0.2)  # instead of 30 s
    url = serve(Agent(delay=1).app)
    args = ["--gateway", gateway(serve, url)] if through_gateway else []
    target = "a2a://planning" if through_gateway else f"a2a://{url}"
    assert "completed" in run({**NODE, "agent": target, **limit}, *args)
    assert "no answer within 0.2 s" in run({**NODE, "agent": target}, *args)


def test_each_node_has_its_own_routing(serve: Serve) -> None:
    """Two nodes of one agent; the first one's limit was used for both (#272)."""
    url = serve(Agent(delay=0.5).app)
    agent = f"a2a://{url}"
    output = run(
        {"agent": agent, "routing": {"timeout_ms": 100}},
        before={"agent": agent, "routing": {"timeout_ms": 8000}},
    )
    assert "no answer within 0.1 s" in output
    assert "Nodes: 1/2 completed" in output
