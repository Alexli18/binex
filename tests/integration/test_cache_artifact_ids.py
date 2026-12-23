"""The node cache with adapters that repeat artifact ids (#230).

Framework adapters name an artifact ``<node>_output``, so runs share ids. Real
CLI, LangChain adapter, SQLite and artifact files.
"""

from __future__ import annotations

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
