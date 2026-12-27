"""Schema migrations: versioned, idempotent, and loud on real errors."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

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


# ---------------------------------------------------------------------------
# Backup before migrating, and upgrade from a database a real release wrote.
# ---------------------------------------------------------------------------

_FIXTURES = Path(__file__).parents[2] / "fixtures" / "sqlite"


def _backups(db: Path) -> list[Path]:
    return sorted(db.parent.glob(f"{db.name}.pre-migration-v*.bak"))


def _legacy_db(db: Path) -> None:
    with sqlite3.connect(db) as con:  # the original v0.1 runs table
        con.execute("""CREATE TABLE runs (
            run_id TEXT PRIMARY KEY, workflow_name TEXT NOT NULL,
            status TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
            total_nodes INTEGER NOT NULL, completed_nodes INTEGER DEFAULT 0,
            failed_nodes INTEGER DEFAULT 0, forked_from TEXT, forked_at_step TEXT)""")
        con.execute("INSERT INTO runs (run_id, workflow_name, status, started_at, "
                    "total_nodes) VALUES ('old', 'wf', 'completed', '2026-01-01', 1)")


@pytest.mark.asyncio
@pytest.mark.parametrize("release", ["0.8.1", "0.9.0", "0.10.0", "0.11.0", "0.11.2", "0.11.3"])
async def test_released_database_upgrades_and_keeps_runs(tmp_path, release):
    db = tmp_path / "binex.db"
    shutil.copyfile(_FIXTURES / f"binex-v{release}.db", db)
    with sqlite3.connect(db) as con:
        (run_id,) = con.execute("SELECT run_id FROM runs").fetchone()
    outdated = _user_version(db) < len(sqlite_mod.MIGRATIONS)

    store = SqliteExecutionStore(str(db))
    await store.initialize()
    try:
        run = await store.get_run(run_id)
        records = await store.list_records(run_id)
        reports = await store.list_calibration_reports()
    finally:
        await store.close()

    assert run is not None
    assert (run.workflow_name, run.status) == ("hello-world", "completed")
    assert len(records) == 2
    assert [r.assertions for r in records] == [None, None]
    assert reports == []
    assert len(_backups(db)) == int(outdated)  # nothing to migrate, nothing to back up
    assert _user_version(db) == len(sqlite_mod.MIGRATIONS)


@pytest.mark.asyncio
async def test_backup_is_taken_before_migrating(tmp_path):
    db = tmp_path / "binex.db"
    _legacy_db(db)

    store = SqliteExecutionStore(str(db))
    await store.initialize()
    await store.close()

    [backup] = _backups(db)
    assert backup.name == "binex.db.pre-migration-v0.bak"
    # The backup is the database exactly as it was: old schema, same rows.
    assert "total_cost" not in _columns(backup, "runs")
    assert _user_version(backup) == 0
    with sqlite3.connect(backup) as con:
        assert con.execute("SELECT run_id FROM runs").fetchall() == [("old",)]
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"runs"}  # taken before CREATE TABLE IF NOT EXISTS ran


@pytest.mark.asyncio
async def test_no_backup_for_a_fresh_or_current_database(tmp_path):
    db = tmp_path / "binex.db"
    for _ in range(2):  # create fresh, then reopen at the latest version
        store = SqliteExecutionStore(str(db))
        await store.initialize()
        await store.close()
    assert _backups(db) == []


@pytest.mark.asyncio
async def test_existing_backup_is_not_overwritten(tmp_path):
    db = tmp_path / "binex.db"
    _legacy_db(db)
    earlier = tmp_path / "binex.db.pre-migration-v0.bak"
    earlier.write_bytes(b"earlier backup")

    store = SqliteExecutionStore(str(db))
    await store.initialize()
    await store.close()

    assert earlier.read_bytes() == b"earlier backup"
    assert _user_version(db) == len(sqlite_mod.MIGRATIONS)


@pytest.mark.asyncio
async def test_failed_backup_stops_the_migration(tmp_path, monkeypatch):
    db = tmp_path / "binex.db"
    _legacy_db(db)

    def _boom(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(sqlite_mod, "_copy_database", _boom)
    store = SqliteExecutionStore(str(db))
    with pytest.raises(OSError, match="disk full"):
        await store.initialize()
    await store.close()

    # Untouched: no migration ran, no new tables, no half-written backup left.
    assert _user_version(db) == 0
    assert "total_cost" not in _columns(db, "runs")
    assert _backups(db) == []
