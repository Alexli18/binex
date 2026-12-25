"""The node cache with adapters that repeat artifact ids (#230).

Framework adapters name an artifact ``<node>_output``, so runs share ids. Real
CLI, LangChain adapter, SQLite and artifact files.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from binex.cli.main import cli

CHAINS = """\
calls = []

class Chain:
    def __init__(self, name):
        self.name = name

    def invoke(self, value):
        calls.append((self.name, value))
        return f"about {self.name}"

cats, dogs, first, second = (Chain(n) for n in ("cats", "dogs", "first", "second"))
"""

FLOW = """\
name: flow
nodes:
  a: {{agent: "langchain://cached_chains.{topic}", outputs: [out]}}
  b: {{agent: "langchain://cached_chains.{reader}", outputs: [out], depends_on: [a]}}
"""


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "cached_chains.py").write_text(CHAINS)
    # The adapter only checks that this package is there; it never imports it
    (tmp_path / "langchain_core.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "cached_chains", raising=False)
    import cached_chains  # type: ignore[import-not-found]

    recorded: list[tuple[str, Any]] = cached_chains.calls
    return recorded


def _run(tmp_path: Path, topic: str, reader: str) -> str:
    path = tmp_path / "flow.yaml"
    path.write_text(FLOW.format(topic=topic, reader=reader))
    result = CliRunner().invoke(cli, ["run", str(path), "--cache", "--json"])
    assert result.exit_code == 0, result.output
    run_id: str = json.loads(result.stdout)["run_id"]
    return run_id


def test_a_hit_returns_the_output_of_the_run_that_was_cached(
    tmp_path: Path, calls: list[tuple[str, Any]],
) -> None:
    for topic in ("cats", "dogs"):
        _run(tmp_path, topic, "first")
    calls.clear()

    for topic in ("cats", "dogs"):
        _run(tmp_path, topic, "second")

    # Node "a" came from the cache, and "b" read the right output of it
    assert calls == [("second", "about cats"), ("second", "about dogs")]


def test_a_pruned_output_is_a_miss_even_if_another_run_has_the_same_id(
    tmp_path: Path, calls: list[tuple[str, Any]],
) -> None:
    cats = _run(tmp_path, "cats", "first")
    _run(tmp_path, "dogs", "first")
    shutil.rmtree(tmp_path / "store" / "artifacts" / cats)
    calls.clear()

    _run(tmp_path, "cats", "second")

    assert calls == [("cats", {}), ("second", "about cats")]


def _binex(*args: str) -> Any:
    result = CliRunner().invoke(cli, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.fixture
def hits(tmp_path: Path, calls: list[tuple[str, Any]]) -> dict[str, str]:
    """Topic -> a run whose node "a" came from the cache."""
    for topic in ("cats", "dogs"):
        _run(tmp_path, topic, "first")
    return {topic: _run(tmp_path, topic, "second") for topic in ("cats", "dogs")}


def test_a_hit_is_read_from_the_run_that_was_cached(tmp_path: Path, hits: dict[str, str]) -> None:
    """#235: by id alone both sides would be the same artifact."""
    replays = {}
    for topic, run_id in hits.items():
        (tmp_path / f"{topic}.yaml").write_text(FLOW.format(topic=topic, reader="second"))
        replays[topic] = _binex(
            "replay", run_id, "--from", "b", "--workflow", str(tmp_path / f"{topic}.yaml"),
        )["run_id"]
    for runs in (hits, replays):
        [a] = [s for s in _binex("diff", runs["cats"], runs["dogs"])["steps"]
               if s["task_id"] == "a"]
        assert (a["content_a"], a["content_b"]) == ("about cats", "about dogs")


async def test_one_artifact_id_of_several_runs(hits: dict[str, str]) -> None:
    from binex.mcp_server.server import mcp

    for topic, run_id in hits.items():
        shown = await asyncio.to_thread(_binex, "artifacts", "show", "a_output", "--run", run_id)
        assert shown["content"] == f"about {topic}"
        tool = await mcp.call_tool("get_artifact", {"artifact_id": "a_output", "run_id": run_id})
        assert f"about {topic}" in str(tool)


@pytest.mark.parametrize("artifact, run", [("a_output", "run_nope"), ("nope", None)])
def test_an_artifact_the_run_does_not_have(
    hits: dict[str, str], artifact: str, run: str | None,
) -> None:
    run = run or hits["cats"]
    result = CliRunner().invoke(cli, ["artifacts", "show", artifact, "--run", run])
    assert result.exit_code == 1
    assert f"Artifact '{artifact}' not found in run '{run}'" in result.output
