"""Schema migrations: versioned, idempotent, and loud on real errors."""

from __future__ import annotations

import sqlite3

import pytest

from binex.stores.backends import sqlite as sqlite_mod
from binex.stores.backends.sqlite import SqliteExecutionStore


def _columns(path, table: str) -> set[str]:
    with sqlite3.connect(path) as con:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def _user_version(path) -> int:
    with sqlite3.connect(path) as con:
        return con.execute("PRAGMA user_version").fetchone()[0]


@pytest.mark.asyncio
async def test_fresh_database_is_stamped_with_latest_version(tmp_path):
    db = tmp_path / "binex.db"
    store = SqliteExecutionStore(str(db))
    await store.initialize()
    await store.close()
    assert _user_version(db) == len(sqlite_mod.MIGRATIONS)
    for table, column, _ in sqlite_mod.MIGRATIONS:
        assert column in _columns(db, table)


@pytest.mark.asyncio
async def test_legacy_database_is_upgraded_and_rows_kept(tmp_path):
    db = tmp_path / "binex.db"
    with sqlite3.connect(db) as con:  # the original v0.1 runs table
        con.execute("""CREATE TABLE runs (
            run_id TEXT PRIMARY KEY, workflow_name TEXT NOT NULL,
            status TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
            total_nodes INTEGER NOT NULL, completed_nodes INTEGER DEFAULT 0,
            failed_nodes INTEGER DEFAULT 0, forked_from TEXT, forked_at_step TEXT)""")
        con.execute("INSERT INTO runs (run_id, workflow_name, status, started_at, "
                    "total_nodes) VALUES ('old', 'wf', 'completed', '2026-01-01', 1)")
    store = SqliteExecutionStore(str(db))
    await store.initialize()
    run = await store.get_run("old")
    await store.close()

    assert run is not None and run.total_cost == 0.0
    assert {"total_cost", "eval_suite_id", "source", "git_sha"} <= _columns(db, "runs")
    assert _user_version(db) == len(sqlite_mod.MIGRATIONS)


@pytest.mark.asyncio
async def test_reinitialising_is_idempotent(tmp_path):
    db = tmp_path / "binex.db"
    for _ in range(2):
        store = SqliteExecutionStore(str(db))
        await store.initialize()
        await store.close()
    assert _user_version(db) == len(sqlite_mod.MIGRATIONS)


@pytest.mark.asyncio
async def test_a_failing_migration_is_not_swallowed(tmp_path, monkeypatch):
    bogus = [*sqlite_mod.MIGRATIONS, ("no_such_table", "x", "TEXT")]
    monkeypatch.setattr(sqlite_mod, "MIGRATIONS", bogus)
    store = SqliteExecutionStore(str(tmp_path / "binex.db"))
    with pytest.raises(Exception, match="no_such_table"):
        await store.initialize()
    await store.close()
