"""What `run` and `debug` say about a run is true (#252)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from binex.cli.main import cli

FLOW = """\
version: 1
name: facts
nodes:
  a:
    agent: local://echo
    system_prompt: About ${user.topic}
    outputs: [out]
  b:
    agent: local://echo
    inputs: {x: "${a.out}", lang: "${user.lang}"}
    outputs: [out]
    depends_on: [a]
  c:
    agent: local://echo
    outputs: [out]
    depends_on: [a]
    when: "${a.out} == nope"
"""


@pytest.fixture(autouse=True)
def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    Path("flow.yaml").write_text(FLOW)


def _binex(*args: str) -> Result:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return result


def test_used_variables_are_not_reported_as_unused() -> None:
    result = _binex("run", "flow.yaml", "--var", "topic=cats", "--var", "lang=en")
    assert "--var" not in result.stderr


def test_unused_and_missing_variables_are_reported() -> None:
    err = _binex("run", "flow.yaml", "--var", "topik=cats", "--var", "lang=en").stderr
    assert "--var 'topik' not referenced" in err
    assert "${user.topic} but no --var 'topic'" in err
    assert "lang" not in err


def test_debug_names_the_skipped_node() -> None:
    _binex("run", "flow.yaml")
    nodes = json.loads(_binex("debug", "latest", "--json").stdout)["nodes"]
    assert {n["node_id"]: n["status"] for n in nodes} == {
        "a": "completed", "b": "completed", "c": "skipped",
    }
