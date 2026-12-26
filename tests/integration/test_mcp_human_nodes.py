"""Workflows with human nodes where nobody can answer: `binex mcp serve` as a real
process, and `binex eval run` (#271)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from binex.cli.main import cli

FLOW = """\
name: flow
nodes:
  ask: {agent: "human://input", outputs: [out]}
  work: {agent: "local://echo", outputs: [out], depends_on: [ask]}
  show: {agent: "human://output", outputs: [out], depends_on: [work]}
"""


@pytest.fixture(autouse=True)
def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "flow.yaml").write_text(FLOW)


async def test_replay_of_a_human_node_does_not_block_the_server() -> None:
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "binex", "mcp", "serve"], env=dict(os.environ),
    )
    async with (
        asyncio.timeout(50),
        stdio_client(server) as (read, write),
        ClientSession(read, write) as session,
    ):
        async def call(tool: str, **arguments: Any) -> dict[str, Any]:
            result = await session.call_tool(tool, arguments)
            data: dict[str, Any] = json.loads(result.content[0].text)  # type: ignore[union-attr]
            return data

        await session.initialize()
        run = await call("run_workflow", path="flow.yaml", inputs={"ask": "sharks"})
        assert run["status"] == "completed", run
        shown = await call("debug_node", run_id=run["run_id"], node_id="show")
        assert "sharks" in json.dumps(shown)

        unanswered = await call("replay_node", run_id=run["run_id"], node_id="ask")
        assert unanswered["status"] == "failed", unanswered
        failed = await call("debug_node", run_id=unanswered["new_run_id"], node_id="ask")
        assert "add one to 'inputs'" in json.dumps(failed)

        again = await call(
            "replay_node", run_id=run["run_id"], node_id="ask", inputs={"ask": "whales"},
        )
        assert again["status"] == "completed", again
        assert "whales" in json.dumps(again["node_output"])


def test_eval_checks_the_output_that_a_person_would_see(tmp_path: Path) -> None:
    """The output node returned the scripted answer, not the result."""
    (tmp_path / "flow.yaml").write_text("""\
name: flow
nodes:
  work: {agent: "local://echo", outputs: [out]}
  show: {agent: "human://output", outputs: [out], depends_on: [work]}
""")
    (tmp_path / "suite.yaml").write_text("""\
name: s
workflow: flow.yaml
cases:
  - {id: one, inputs: {topic: cats}, asserts: [{type: contains, value: "no input"}]}
  - {id: two, inputs: {}, asserts: [{type: contains, value: "no input"}]}
""")
    result = CliRunner().invoke(cli, ["eval", "run", "suite.yaml", "--json"])
    data = json.loads(result.stdout)
    asserts = {c["case_id"]: [a["status"] for a in c["assert_results"]] for c in data["cases"]}
    assert asserts == {"one": ["passed"], "two": ["passed"]}, result.output
