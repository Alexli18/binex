"""Every way to run a workflow finds the agents of `binex run` (#236). Real CLI and store."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli import get_stores
from binex.cli.explore_replay import _replay_execute
from binex.cli.main import cli

MODULE = """\
class Chain:
    def invoke(self, value):
        return "from the chain"

chain = Chain()

class Plugin:
    prefix = "mine"

    def create_adapter(self, uri, config):
        from binex.adapters.local import LocalPythonAdapter
        from binex.models.artifact import Artifact, Lineage

        async def handler(task, inputs):
            return [Artifact(id="out", run_id=task.run_id, type="text",
                             content="from the class",
                             lineage=Lineage(produced_by=task.node_id))]

        return LocalPythonAdapter(handler=handler)
"""

AGENTS = {
    "the chain": '{agent: "langchain://eval_plugin_mod.chain", outputs: [out]}',
    "the class": (
        '{agent: "mine://x", outputs: [out], '
        "config: {adapter_class: eval_plugin_mod.Plugin}}"
    ),
}


@pytest.fixture(params=AGENTS)
def name(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> str:
    """The agent's kind; flow.yaml in tmp_path uses it."""
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "eval_plugin_mod.py").write_text(MODULE)
    # The adapter only checks that this package is there; it never imports it
    (tmp_path / "langchain_core.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "eval_plugin_mod", raising=False)
    agent = AGENTS[request.param]
    (tmp_path / "flow.yaml").write_text(f"name: flow\nnodes:\n  a: {agent}\n")
    kind: str = request.param
    return kind


def test_eval_run(name: str, tmp_path: Path) -> None:
    suite = tmp_path / "suite.yaml"
    suite.write_text(
        "name: plugins\nworkflow: flow.yaml\ncases:\n"
        f'  - {{id: one, asserts: [{{type: contains, node: a, value: "from {name}"}}]}}\n'
    )

    result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])

    case = json.loads(result.stdout)["cases"][0]
    assert case["error"] is None
    assert [a["status"] for a in case["assert_results"]] == ["passed"]
    assert result.exit_code == 0


def test_replay_from_explore(name: str, tmp_path: Path) -> None:
    flow = str(tmp_path / "flow.yaml")
    first = json.loads(CliRunner().invoke(cli, ["run", flow, "--json"]).stdout)

    async def replay() -> tuple[str | None, list[str]]:
        exec_store, art_store = get_stores()
        try:
            run_id = await _replay_execute(exec_store, art_store, first["run_id"], flow, "a", {})
            made = await art_store.list_by_run(run_id) if run_id else []
            return run_id, [a.content for a in made]
        finally:
            await exec_store.close()

    run_id, contents = asyncio.run(replay())
    assert run_id is not None
    assert contents == [f"from {name}"]


def test_each_node_has_its_own_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two nodes of one plugin agent: the config of the first was used for both (#272)."""
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "own_config_mod.py").write_text(
        MODULE.replace('"from the class"', 'config["say"]').replace('"out"', "task.node_id"),
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    node = 'agent: "mine://x", outputs: [out], config: {adapter_class: own_config_mod.Plugin'
    (tmp_path / "flow.yaml").write_text(
        f"name: flow\nnodes:\n  a: {{{node}, say: one}}}}\n"
        f"  b: {{{node}, say: two}}, depends_on: [a]}}\n",
    )
    result = CliRunner().invoke(cli, ["run", str(tmp_path / "flow.yaml")])
    assert result.exit_code == 0, result.output
    contents = {
        json.loads(p.read_text())["lineage"]["produced_by"]: json.loads(p.read_text())["content"]
        for p in (tmp_path / "store").rglob("*.json") if "artifacts" in p.parts
    }
    assert contents == {"a": "one", "b": "two"}
