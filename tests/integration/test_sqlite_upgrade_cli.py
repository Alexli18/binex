"""Upgrading a database written by the previous release, through the CLI.

The fixture was written by `binex==0.8.1` from PyPI (see
tests/fixtures/sqlite/README.md). The first command run by the new version must
back it up, migrate it, and still show the old run.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.stores.backends.sqlite import MIGRATIONS

_V081_DB = Path(__file__).parents[1] / "fixtures" / "sqlite" / "binex-v0.8.1.db"


def _dump(path: Path) -> list[str]:
    with sqlite3.connect(path) as con:
        return list(con.iterdump())


def test_debug_on_a_v081_store_backs_up_and_reads_old_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    db = store / "binex.db"
    shutil.copyfile(_V081_DB, db)
    monkeypatch.setenv("BINEX_STORE_PATH", str(store))
    with sqlite3.connect(db) as con:
        (run_id,) = con.execute("SELECT run_id FROM runs").fetchone()

    result = CliRunner().invoke(cli, ["debug", run_id])

    assert result.exit_code == 0, result.output
    assert "hello-world" in result.output
    backup = store / "binex.db.pre-migration-v0.bak"
    # Same schema and rows as the release wrote (header counters may differ).
    assert _dump(backup) == _dump(_V081_DB)
    with sqlite3.connect(db) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
