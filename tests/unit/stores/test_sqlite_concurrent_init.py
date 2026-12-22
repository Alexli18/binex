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
    # Twenty databases: one alone hits the race only now and then.
    code = (
        "import asyncio, sys\n"
        "from binex.stores.backends.sqlite import SqliteExecutionStore\n"
        "async def main():\n"
        "    print('ready', flush=True)\n"
        "    for line in sys.stdin:\n"
        "        store = SqliteExecutionStore(line.strip())\n"
        "        try: await store.list_runs()\n"
        "        finally: await store.close()\n"
        "        print('ok', flush=True)\n"
        "asyncio.run(main())\n"
    )
    paths = [tmp_path / f"{n}.db" for n in range(20)]
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code], text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for _ in range(4)
    ]
    try:
        for proc in procs:
            assert proc.stdout.readline() == "ready\n"
        for path in paths:
            for proc in procs:
                proc.stdin.write(f"{path}\n")
                proc.stdin.flush()
            for proc in procs:
                if proc.stdout.readline() != "ok\n":
                    pytest.fail(proc.communicate(timeout=30)[1])
        for proc in procs:
            _, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    for path in paths:
        with sqlite3.connect(path) as conn:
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
