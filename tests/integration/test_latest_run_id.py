"""``latest`` as the run id, in every command that takes one (#220)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing

import click
import pytest
from click.testing import CliRunner, Result

from binex.cli.main import cli
from binex.cli.run_id import RunIdType

WORKFLOW = """\
name: w
nodes:
  a: {agent: "local://echo", outputs: [o]}
  b: {agent: "local://echo", outputs: [o], depends_on: [a]}
"""


def _binex(*args: str, **kwargs: str) -> Result:
    return CliRunner().invoke(cli, list(args), **kwargs)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    (tmp_path / "w.yaml").write_text(WORKFLOW)
    return tmp_path


@pytest.fixture
def runs(workspace) -> list[str]:
    """Ids of two finished runs, the older one first."""
    ids = []
    for _ in range(2):
        done = _binex("run", "w.yaml", "--json")
        assert done.exit_code == 0, done.output
        ids.append(json.loads(done.stdout)["run_id"])
    return ids


@pytest.mark.parametrize("command", [
    "debug {} --json",
    "trace {} --json",
    "trace timeline {}",
    "trace node {} b --json",
    "trace graph {} --json",
    "diagnose {} --json",
    "cost show {} --json",
    "cost history {} --json",
    "cost simulate {} --all-nodes gpt-4o-mini --json",
    "artifacts list {} --json",
    "diff {old} {} --json",
    "bisect runs {old} {} --json",
    "workflow compare {old} {}",
    "cancel {}",
])
def test_latest_gives_the_same_as_the_real_id(runs, command):
    old, new = runs
    by_id = _binex(*command.format(new, old=old).split())
    by_name = _binex(*command.format("latest", old=old).split())
    assert (by_name.exit_code, by_name.output) == (by_id.exit_code, by_id.output)
    # ... and that is an answer about this run, not two equal "not found"
    assert "not found" not in by_id.output
    assert "No records" not in by_id.output


def test_export_names_the_folder_after_the_real_id(runs, workspace):
    done = _binex("export", "latest")
    assert done.exit_code == 0, done.output
    assert (workspace / f"binex-export-{runs[1]}" / "runs.csv").exists()


def test_replay_forks_the_latest_run(runs):
    done = _binex("replay", "latest", "--from", "b", "--json")
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout)["forked_from"] == runs[1]


def test_resume_continues_the_latest_run(runs, workspace):
    with closing(sqlite3.connect(workspace / "store" / "binex.db")) as db, db:
        db.execute("UPDATE runs SET status = 'failed' WHERE run_id = ?", (runs[1],))
    done = _binex("resume", "latest", "--from", "b", "--json")
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout)["resumed_from"] == runs[1]


def test_explore_opens_the_latest_run(runs):
    done = _binex("explore", "latest", input="q\n")
    assert done.exit_code == 0, done.output
    assert runs[1] in done.output


def test_without_any_runs(workspace):
    done = _binex("trace", "latest")
    assert done.exit_code == 1
    assert "there are no runs yet" in done.stderr


def _arguments(
    command: click.Command, path: str = "binex",
) -> Iterator[tuple[str, click.Argument]]:
    if isinstance(command, click.Group):
        for name, sub in command.commands.items():
            yield from _arguments(sub, f"{path} {name}")
    for param in command.params:
        if isinstance(param, click.Argument):
            yield path, param


def test_every_run_id_argument_understands_latest():
    run_ids = [
        (path, arg) for path, arg in _arguments(cli)
        if re.search(r"(^|_)run(_|$)", arg.name or "")
    ]
    assert len(run_ids) >= 19
    without = [
        f"{path} {arg.name}" for path, arg in run_ids if not isinstance(arg.type, RunIdType)
    ]
    assert without == []
