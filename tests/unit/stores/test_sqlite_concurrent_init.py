"""Opening one database from several tasks or processes at once (#213)."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import sys
import threading

import pytest

from binex.stores.backends import sqlite as sqlite_mod
from binex.stores.backends.sqlite import MIGRATIONS, SqliteExecutionStore


async def test_tasks_sharing_a_store_open_it_once(tmp_path, monkeypatch):
    opened = []
    connect = sqlite_mod.aiosqlite.connect
    monkeypatch.setattr(
        sqlite_mod.aiosqlite, "connect",
        lambda *a, **k: opened.append(a) or connect(*a, **k),
    )
    store = SqliteExecutionStore(str(tmp_path / "binex.db"))
    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(store.list_runs() for _ in range(8))), 20,
        )
    finally:
        await store.close()
    assert results == [[]] * 8
    assert len(opened) == 1


def test_processes_can_open_a_new_database_together(tmp_path):
    code = (
        "import asyncio, sys\n"
        "from binex.stores.backends.sqlite import SqliteExecutionStore\n"
        "async def main():\n"
        "    store = SqliteExecutionStore(sys.argv[1])\n"
        "    print('ready', flush=True); sys.stdin.readline()\n"
        "    try: await store.list_runs()\n"
        "    finally: await store.close()\n"
        "asyncio.run(main())\n"
    )
    db = tmp_path / "binex.db"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(db)], text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for _ in range(4)
    ]
    try:
        for proc in procs:
            assert proc.stdout.readline() == "ready\n"
        for proc in procs:
            proc.stdin.write("\n")
            proc.stdin.flush()
        for proc in procs:
            _, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (len(MIGRATIONS),)


async def test_a_failed_migration_changes_nothing_and_closes(tmp_path, monkeypatch):
    db = tmp_path / "binex.db"
    monkeypatch.setattr(sqlite_mod, "MIGRATIONS", [
        ("runs", "added_first", "TEXT"), ("no_such_table", "x", "TEXT"),
    ])
    threads = set(threading.enumerate())
    store = SqliteExecutionStore(str(db))
    with pytest.raises(RuntimeError, match="no_such_table"):
        await store.list_runs()

    assert store._db is None
    # A connection left open keeps its thread, and then the process never exits.
    assert not [t for t in set(threading.enumerate()) - threads
                if "asyncio" not in t.name and t.is_alive()]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    assert "added_first" not in columns
