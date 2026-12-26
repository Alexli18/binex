"""SQLite execution store backend using aiosqlite."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

import aiosqlite

from binex.models.cache import CacheEntry
from binex.models.cost import CostRecord, RunCostSummary
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus

logger = logging.getLogger(__name__)

BUSY_TIMEOUT_MS = 5000

# Additive schema migrations, applied in order and recorded in
# ``PRAGMA user_version``. Append only — never reorder or remove an entry.
MIGRATIONS: list[tuple[str, str, str]] = [
    ("runs", "total_cost", "REAL DEFAULT 0.0"),
    ("runs", "workflow_path", "TEXT"),
    ("runs", "skipped_nodes", "INTEGER DEFAULT 0"),
    ("runs", "workflow_hash", "TEXT"),
    ("runs", "resumed_from", "TEXT"),
    ("runs", "git_sha", "TEXT"),                       # #72
    ("runs", "git_dirty", "INTEGER DEFAULT 0"),        # #72
    ("runs", "observed", "INTEGER DEFAULT 0"),         # #73
    ("execution_records", "trace_events", "TEXT"),
    ("execution_records", "requested_model", "TEXT"),  # #66
    ("execution_records", "actual_model", "TEXT"),     # #66
    ("cost_records", "unit", "TEXT DEFAULT 'tokens'"),       # #79
    ("cost_records", "quantity", "REAL"),                    # #79
    ("cost_records", "unit_price", "REAL"),                  # #79
    ("cost_records", "provenance", "TEXT DEFAULT 'litellm'"),  # #79
    ("cao_sessions", "session_name", "TEXT"),
    ("runs", "eval_suite_id", "TEXT"),
    ("runs", "eval_case_id", "TEXT"),
    ("runs", "source", "TEXT"),
    ("execution_records", "assertions", "TEXT"),       # #181
    # The table itself is created in initialize(); the entry makes its arrival a
    # version of the schema, so that an existing database is backed up first.
    ("calibration_reports", "items", "TEXT"),          # #180
    ("execution_records", "output_run_id", "TEXT"),    # #235
]


def _copy_database(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    """Copy a whole database with SQLite's online backup API (WAL included)."""
    src.backup(dst)


def backup_path(db_path: str, version: int) -> str:
    """Where the copy taken before migrating from ``version`` is written."""
    return f"{db_path}.pre-migration-v{version}.bak"


def backup_before_migration(db_path: str) -> str | None:
    """Copy an existing database before any migration touches it.

    Returns the backup path, or ``None`` when there is nothing to protect: no
    file yet, an empty database, or one already at the latest version. An
    existing backup for the same version is kept (it is the older, untouched
    copy). If the copy fails, the partial file is removed and the error
    propagates — the caller must not migrate without a backup.
    """
    if not os.path.exists(db_path):
        return None
    with closing(sqlite3.connect(db_path)) as src:
        (version,) = src.execute("PRAGMA user_version").fetchone()
        (tables,) = src.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
        ).fetchone()
        if tables == 0 or version >= len(MIGRATIONS):
            return None
        target = backup_path(db_path, version)
        if os.path.exists(target):
            return target
        try:
            with closing(sqlite3.connect(target)) as dst:
                _copy_database(src, dst)
        except BaseException:
            if os.path.exists(target):
                os.remove(target)
            raise
    logger.info("Backed up %s before migrating from schema v%d: %s",
                db_path, version, target)
    return target


class SqliteExecutionStore:
    """SQLite-backed execution store."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._initialized = False
        # Tasks sharing this store (eval --parallel) must not open it twice (#213).
        self._init_lock = asyncio.Lock()
        # In-memory running totals: invalidated on close/reinit
        self._node_costs: dict[str, dict[str, float]] = {}
        self._judge_costs: dict[str, float] = {}  # run_id -> judge spend (#147)

    async def _ensure_initialized(self) -> aiosqlite.Connection:
        if not self._initialized:
            async with self._init_lock:
                if not self._initialized:  # another task may have done it
                    await self._open()
        assert self._db is not None
        return self._db

    async def initialize(self) -> None:
        async with self._init_lock:
            await self._open()

    async def _open(self) -> None:
        """Connect and bring the schema up to date. Call with the lock held."""
        try:
            await self._connect()
        except BaseException:
            # An open connection keeps its worker thread, and the process, alive.
            await self.close()
            raise

    async def _connect(self) -> None:
        if self._db is not None:
            # Idempotent re-init: close the old connection or its aiosqlite
            # worker thread leaks and blocks interpreter shutdown.
            await self.close()
        os.makedirs(os.path.dirname(self._db_path) or ".", exist_ok=True)
        # Before anything below changes the file (journal mode, new tables,
        # ALTERs): an older database is copied aside, or we stop here.
        await asyncio.to_thread(backup_before_migration, self._db_path)
        self._db = await aiosqlite.connect(self._db_path)
        # WAL lets the Web UI read run data while the orchestrator writes,
        # instead of raising "database is locked" in rollback-journal mode.
        # busy_timeout waits out brief write locks; synchronous=NORMAL is the
        # safe, recommended pairing with WAL.
        await self._db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        await self._enable_wal()
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                workflow_name TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                total_nodes INTEGER NOT NULL,
                completed_nodes INTEGER DEFAULT 0,
                failed_nodes INTEGER DEFAULT 0,
                skipped_nodes INTEGER DEFAULT 0,
                forked_from TEXT,
                forked_at_step TEXT,
                total_cost REAL DEFAULT 0.0,
                workflow_path TEXT,
                resumed_from TEXT,
                git_sha TEXT,
                git_dirty INTEGER DEFAULT 0,
                observed INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS execution_records (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                parent_task_id TEXT,
                agent_id TEXT NOT NULL,
                status TEXT NOT NULL,
                input_artifact_refs TEXT DEFAULT '[]',
                output_artifact_refs TEXT DEFAULT '[]',
                prompt TEXT,
                model TEXT,
                tool_calls TEXT,
                latency_ms INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                error TEXT,
                trace_events TEXT,
                requested_model TEXT,
                actual_model TEXT,
                assertions TEXT
            );
            CREATE TABLE IF NOT EXISTS cost_records (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                cost REAL NOT NULL DEFAULT 0.0,
                currency TEXT NOT NULL DEFAULT 'USD',
                source TEXT NOT NULL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                model TEXT,
                timestamp TEXT NOT NULL,
                unit TEXT DEFAULT 'tokens',
                quantity REAL,
                unit_price REAL,
                provenance TEXT DEFAULT 'litellm'
            );
            CREATE TABLE IF NOT EXISTS cao_sessions (
                terminal_id  TEXT PRIMARY KEY,
                run_id       TEXT NOT NULL,
                node_name    TEXT NOT NULL,
                session_name TEXT,
                started_at   TEXT NOT NULL,
                completed_at TEXT,
                status       TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS workflow_snapshots (
                hash TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                version INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cache_entries (
                cache_key TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                artifact_ids TEXT NOT NULL,
                saved_cost REAL DEFAULT 0.0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_execution_records_run_id
                ON execution_records (run_id);
            CREATE INDEX IF NOT EXISTS idx_execution_records_run_task
                ON execution_records (run_id, task_id);
            CREATE INDEX IF NOT EXISTS idx_cost_records_run_id
                ON cost_records (run_id);
            CREATE INDEX IF NOT EXISTS idx_cost_records_run_task
                ON cost_records (run_id, task_id);
            CREATE INDEX IF NOT EXISTS idx_cost_records_covering
                ON cost_records (run_id, task_id, cost);
            CREATE INDEX IF NOT EXISTS idx_cao_sessions_status
                ON cao_sessions (status);
            CREATE TABLE IF NOT EXISTS eval_baselines (
                suite_name TEXT NOT NULL,
                case_id    TEXT NOT NULL,
                run_id     TEXT NOT NULL,
                blessed_at TEXT NOT NULL,
                PRIMARY KEY (suite_name, case_id)
            );
            CREATE TABLE IF NOT EXISTS eval_results (
                id          TEXT PRIMARY KEY,
                suite_name  TEXT NOT NULL,
                suite_path  TEXT,
                executed_at TEXT NOT NULL,
                payload     TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_eval_results_suite
                ON eval_results (suite_name);
            CREATE TABLE IF NOT EXISTS calibration_reports (
                id          TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                executed_at TEXT NOT NULL,
                report      TEXT NOT NULL,
                items       TEXT
            );
        """)
        await self._apply_migrations()
        await self._db.commit()

        # Must be set before the orphan check below: mark_cao_sessions_orphaned
        # goes through _ensure_initialized, which would otherwise re-enter
        # initialize() recursively, leaking one connection per iteration.
        self._initialized = True

        # Auto-orphan any active CAO sessions from previous crashed runs
        try:
            cursor = await self._db.execute(
                "SELECT terminal_id FROM cao_sessions WHERE status = 'active'"
            )
            rows = await cursor.fetchall()
            stale_ids = [r[0] for r in rows]
            if stale_ids:
                await self.mark_cao_sessions_orphaned(stale_ids)
                logger.info(
                    "Marked %d stale CAO sessions as orphaned on startup",
                    len(stale_ids),
                )
        except Exception as exc:
            logger.debug("CAO session orphan check failed: %s", exc)

    async def _enable_wal(self) -> None:
        """Switch to WAL, waiting while another connection does the same.

        SQLite may answer SQLITE_BUSY to this switch at once, without honouring
        ``busy_timeout``, when several connections open a new file together.
        """
        assert self._db is not None
        deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
        while True:
            try:
                await self._db.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() > deadline:
                    raise
            await asyncio.sleep(0.02)

    async def _apply_migrations(self) -> None:
        """Bring an older database up to the current schema.

        ``PRAGMA user_version`` records how many entries of :data:`MIGRATIONS`
        have been applied; only newer ones run. Each adds a column only if it
        is missing (databases from before versioning already have some), and
        any other error propagates instead of being logged at debug level and
        leaving a half-migrated schema behind.
        """
        assert self._db is not None
        if await self._schema_version() >= len(MIGRATIONS):
            return
        # Take the write lock first and read the version again under it:
        # another process may be migrating the same file. All or nothing.
        await self._db.execute("BEGIN IMMEDIATE")
        try:
            for index in range(await self._schema_version(), len(MIGRATIONS)):
                table, column, decl = MIGRATIONS[index]
                cursor = await self._db.execute(f"PRAGMA table_info({table})")
                existing = {r[1] for r in await cursor.fetchall()}
                if not existing:
                    raise RuntimeError(
                        f"migration {index + 1}: table {table!r} does not exist"
                    )
                if column not in existing:
                    await self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                # PRAGMA can't take bound parameters; index is a trusted int.
                await self._db.execute(f"PRAGMA user_version = {index + 1}")
            await self._db.commit()
        except BaseException:
            await self._db.rollback()
            raise

    async def _schema_version(self) -> int:
        assert self._db is not None
        cursor = await self._db.execute("PRAGMA user_version")
        row = await cursor.fetchone()
        return row[0] if row else 0

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None
            self._initialized = False

    @staticmethod
    def _run_row(run: RunSummary) -> dict[str, Any]:
        """Column values of *run* in the ``runs`` table."""
        return {
            "run_id": run.run_id,
            "workflow_name": run.workflow_name,
            "status": run.status,
            "started_at": run.started_at.isoformat(),
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "total_nodes": run.total_nodes,
            "completed_nodes": run.completed_nodes,
            "failed_nodes": run.failed_nodes,
            "skipped_nodes": run.skipped_nodes,
            "forked_from": run.forked_from,
            "forked_at_step": run.forked_at_step,
            "total_cost": run.total_cost,
            "workflow_path": run.workflow_path,
            "workflow_hash": run.workflow_hash,
            "resumed_from": run.resumed_from,
            "git_sha": run.git_sha,
            "git_dirty": int(run.git_dirty),
            "observed": int(run.observed),
            "eval_suite_id": run.eval_suite_id,
            "eval_case_id": run.eval_case_id,
            "source": run.source,
        }

    async def create_run(self, run_summary: RunSummary) -> None:
        db = await self._ensure_initialized()
        await db.execute(
            """INSERT INTO runs (run_id, workflow_name, status, started_at,
               completed_at, total_nodes, completed_nodes, failed_nodes,
               skipped_nodes, forked_from, forked_at_step, total_cost,
               workflow_path, workflow_hash, resumed_from, git_sha, git_dirty,
               observed, eval_suite_id, eval_case_id, source)
               VALUES (:run_id, :workflow_name, :status, :started_at,
               :completed_at, :total_nodes, :completed_nodes, :failed_nodes,
               :skipped_nodes, :forked_from, :forked_at_step, :total_cost,
               :workflow_path, :workflow_hash, :resumed_from, :git_sha, :git_dirty,
               :observed, :eval_suite_id, :eval_case_id, :source)""",
            self._run_row(run_summary),
        )
        await db.commit()

    async def get_run(self, run_id: str) -> RunSummary | None:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            self._RUNS_SELECT + " WHERE run_id = ?",
            (run_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return self._row_to_run_summary(row)

    async def update_run(self, run_summary: RunSummary) -> None:
        db = await self._ensure_initialized()
        await db.execute(
            """UPDATE runs SET workflow_name=:workflow_name, status=:status,
               started_at=:started_at, completed_at=:completed_at,
               total_nodes=:total_nodes, completed_nodes=:completed_nodes,
               failed_nodes=:failed_nodes, skipped_nodes=:skipped_nodes,
               forked_from=:forked_from, forked_at_step=:forked_at_step,
               total_cost=:total_cost, workflow_path=:workflow_path,
               workflow_hash=:workflow_hash, resumed_from=:resumed_from,
               git_sha=:git_sha, git_dirty=:git_dirty, observed=:observed,
               eval_suite_id=:eval_suite_id, eval_case_id=:eval_case_id,
               source=:source
               WHERE run_id=:run_id""",
            self._run_row(run_summary),
        )
        await db.commit()

    _RUNS_SELECT = (
        "SELECT run_id, workflow_name, status, started_at, completed_at,"
        " total_nodes, completed_nodes, failed_nodes, skipped_nodes,"
        " forked_from, forked_at_step, total_cost, workflow_path,"
        " workflow_hash, resumed_from, git_sha, git_dirty, observed,"
        " eval_suite_id, eval_case_id, source FROM runs"
    )

    async def list_runs(
        self,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RunSummary]:
        db = await self._ensure_initialized()
        query = self._RUNS_SELECT
        params: list[int] = []
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset:
            # SQLite requires LIMIT when OFFSET is used; use -1 for unlimited.
            query += " LIMIT -1 OFFSET ?"
            params.append(offset)
        cursor = await db.execute(query, params)
        rows = await cursor.fetchall()
        return [self._row_to_run_summary(row) for row in rows]

    async def record(self, execution_record: ExecutionRecord) -> None:
        db = await self._ensure_initialized()
        await db.execute(
            """INSERT INTO execution_records (id, run_id, task_id, parent_task_id,
               agent_id, status, input_artifact_refs, output_artifact_refs,
               prompt, model, tool_calls, latency_ms, timestamp, trace_id, error,
               trace_events, requested_model, actual_model, assertions, output_run_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                execution_record.id,
                execution_record.run_id,
                execution_record.task_id,
                execution_record.parent_task_id,
                execution_record.agent_id,
                execution_record.status.value,
                json.dumps(execution_record.input_artifact_refs),
                json.dumps(execution_record.output_artifact_refs),
                execution_record.prompt,
                execution_record.model,
                json.dumps(execution_record.tool_calls) if execution_record.tool_calls else None,
                execution_record.latency_ms,
                execution_record.timestamp.isoformat(),
                execution_record.trace_id,
                execution_record.error,
                json.dumps(execution_record.trace_events)
                if execution_record.trace_events
                else None,
                execution_record.requested_model,
                execution_record.actual_model,
                json.dumps([a.model_dump(mode="json") for a in execution_record.assertions])
                if execution_record.assertions is not None
                else None,
                execution_record.output_run_id,
            ),
        )
        await db.commit()

    async def get_step(self, run_id: str, task_id: str) -> ExecutionRecord | None:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT * FROM execution_records WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return self._row_to_execution_record(row)

    async def list_records(self, run_id: str) -> list[ExecutionRecord]:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT * FROM execution_records WHERE run_id = ? ORDER BY rowid", (run_id,)
        )
        rows = await cursor.fetchall()
        return [self._row_to_execution_record(row) for row in rows]

    @staticmethod
    def _row_to_run_summary(row: aiosqlite.Row | tuple) -> RunSummary:  # type: ignore[type-arg]
        return RunSummary(
            run_id=row[0],
            workflow_name=row[1],
            status=row[2],
            started_at=datetime.fromisoformat(row[3]),
            completed_at=datetime.fromisoformat(row[4]) if row[4] else None,
            total_nodes=row[5],
            completed_nodes=row[6],
            failed_nodes=row[7],
            skipped_nodes=row[8] if row[8] is not None else 0,
            forked_from=row[9] if len(row) > 9 else None,
            forked_at_step=row[10] if len(row) > 10 else None,
            total_cost=float(row[11]) if row[11] is not None else 0.0,
            workflow_path=row[12] if row[12] is not None else None,
            workflow_hash=str(row[13]) if row[13] is not None else None,
            resumed_from=row[14] if len(row) > 14 and row[14] is not None else None,
            git_sha=row[15] if len(row) > 15 and row[15] is not None else None,
            git_dirty=bool(row[16]) if len(row) > 16 and row[16] is not None else False,
            observed=bool(row[17]) if len(row) > 17 and row[17] is not None else False,
            eval_suite_id=row[18] if len(row) > 18 and row[18] is not None else None,
            eval_case_id=row[19] if len(row) > 19 and row[19] is not None else None,
            source=row[20] if len(row) > 20 and row[20] is not None else None,
        )

    async def record_cost(self, cost_record: CostRecord) -> None:
        db = await self._ensure_initialized()
        await db.execute(
            """INSERT INTO cost_records (id, run_id, task_id, cost, currency,
               source, prompt_tokens, completion_tokens, model, timestamp,
               unit, quantity, unit_price, provenance)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                cost_record.id,
                cost_record.run_id,
                cost_record.task_id,
                cost_record.cost,
                cost_record.currency,
                cost_record.source,
                cost_record.prompt_tokens,
                cost_record.completion_tokens,
                cost_record.model,
                cost_record.timestamp.isoformat(),
                cost_record.unit,
                cost_record.quantity,
                cost_record.unit_price,
                cost_record.provenance,
            ),
        )
        await db.commit()
        # Update in-memory running totals. Replay (#74) is experimentation spend
        # and is excluded from run-level aggregation; judge spend (#147) is kept
        # apart from the nodes' costs.
        if cost_record.source == "judge":
            self._judge_costs[cost_record.run_id] = (
                self._judge_costs.get(cost_record.run_id, 0.0) + cost_record.cost
            )
        elif cost_record.source != "replay":
            run_totals = self._node_costs.setdefault(cost_record.run_id, {})
            run_totals[cost_record.task_id] = (
                run_totals.get(cost_record.task_id, 0.0) + cost_record.cost
            )

    async def list_costs(self, run_id: str) -> list[CostRecord]:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT * FROM cost_records WHERE run_id = ? ORDER BY timestamp",
            (run_id,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_cost_record(row) for row in rows]

    async def list_costs_batch(self, run_ids: list[str]) -> list[CostRecord]:
        """Fetch cost records for multiple run_ids in a single query."""
        if not run_ids:
            return []
        db = await self._ensure_initialized()
        ph = ",".join("?" for _ in run_ids)
        cursor = await db.execute(
            "SELECT * FROM cost_records WHERE run_id IN (" + ph + ") ORDER BY timestamp",
            run_ids,
        )
        rows = await cursor.fetchall()
        return [self._row_to_cost_record(row) for row in rows]

    async def get_cost_aggregations(
        self, run_ids: list[str],
    ) -> dict[str, list[dict[str, Any]]]:
        """Return SQL-aggregated cost breakdowns by model, node, and date."""
        if not run_ids:
            return {"by_model": [], "by_node": [], "by_date": []}
        db = await self._ensure_initialized()
        ph = ",".join("?" for _ in run_ids)
        in_clause = "(" + ph + ")"

        # By model
        cursor = await db.execute(
            "SELECT COALESCE(model, 'unknown') as m, SUM(cost) as total, COUNT(*) as cnt "
            "FROM cost_records WHERE run_id IN " + in_clause + " "
            "GROUP BY m ORDER BY total DESC",
            run_ids,
        )
        by_model = [
            {"model": row[0], "cost": round(row[1], 6), "count": row[2]}
            for row in await cursor.fetchall()
        ]

        # By node (task_id)
        cursor = await db.execute(
            "SELECT task_id, SUM(cost) as total, COUNT(*) as cnt "
            "FROM cost_records WHERE run_id IN " + in_clause + " "
            "GROUP BY task_id ORDER BY total DESC",
            run_ids,
        )
        by_node = [
            {"node_id": row[0], "cost": round(row[1], 6), "count": row[2]}
            for row in await cursor.fetchall()
        ]

        # By date
        cursor = await db.execute(
            "SELECT DATE(timestamp) as d, SUM(cost) as total, COUNT(DISTINCT run_id) as runs "
            "FROM cost_records WHERE run_id IN " + in_clause + " "
            "GROUP BY d ORDER BY d",
            run_ids,
        )
        by_date = [
            {"date": row[0], "cost": round(row[1], 6), "runs": row[2]}
            for row in await cursor.fetchall()
        ]

        return {"by_model": by_model, "by_node": by_node, "by_date": by_date}

    async def get_node_cost(self, run_id: str, task_id: str) -> float:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT COALESCE(SUM(cost), 0) FROM cost_records WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        )
        row = await cursor.fetchone()
        return float(row[0]) if row is not None else 0.0

    async def get_run_cost_summary(self, run_id: str) -> RunCostSummary:
        # Serve from in-memory totals if available (populated by record_cost)
        if run_id in self._node_costs or run_id in self._judge_costs:
            node_costs = dict(self._node_costs.get(run_id, {}))
            judge_cost = self._judge_costs.get(run_id, 0.0)
            return RunCostSummary(
                run_id=run_id,
                total_cost=sum(node_costs.values()) + judge_cost,
                node_costs=node_costs,
                judge_cost=judge_cost,
            )
        # Fallback to SQL for runs recorded by other store instances or before restart
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT task_id, SUM(cost) FROM cost_records "
            "WHERE run_id = ? AND source NOT IN ('replay', 'judge') GROUP BY task_id",
            (run_id,),
        )
        node_costs = {row[0]: float(row[1]) for row in await cursor.fetchall()}
        cursor = await db.execute(
            "SELECT COALESCE(SUM(cost), 0) FROM cost_records "
            "WHERE run_id = ? AND source = 'judge'",
            (run_id,),
        )
        row = await cursor.fetchone()
        judge_cost = float(row[0]) if row is not None else 0.0
        return RunCostSummary(
            run_id=run_id,
            total_cost=sum(node_costs.values()) + judge_cost,
            node_costs=node_costs,
            judge_cost=judge_cost,
        )

    @staticmethod
    def _row_to_cost_record(row: aiosqlite.Row | tuple) -> CostRecord:  # type: ignore[type-arg]
        return CostRecord(
            id=row[0],
            run_id=row[1],
            task_id=row[2],
            cost=row[3],
            currency=row[4],
            source=row[5],
            prompt_tokens=row[6],
            completion_tokens=row[7],
            model=row[8],
            timestamp=datetime.fromisoformat(row[9]),
            unit=row[10] if len(row) > 10 and row[10] is not None else "tokens",
            quantity=row[11] if len(row) > 11 else None,
            unit_price=row[12] if len(row) > 12 else None,
            provenance=row[13] if len(row) > 13 and row[13] is not None else "litellm",
        )

    @staticmethod
    def _row_to_execution_record(row: aiosqlite.Row | tuple) -> ExecutionRecord:  # type: ignore[type-arg]
        return ExecutionRecord(
            id=row[0],
            run_id=row[1],
            task_id=row[2],
            parent_task_id=row[3],
            agent_id=row[4],
            status=TaskStatus(row[5]),
            input_artifact_refs=json.loads(row[6]),
            output_artifact_refs=json.loads(row[7]),
            prompt=row[8],
            model=row[9],
            tool_calls=json.loads(row[10]) if row[10] else None,
            latency_ms=row[11],
            timestamp=datetime.fromisoformat(row[12]),
            trace_id=row[13],
            error=row[14],
            trace_events=json.loads(row[15]) if len(row) > 15 and row[15] else None,
            requested_model=row[16] if len(row) > 16 else None,
            actual_model=row[17] if len(row) > 17 else None,
            assertions=json.loads(row[18]) if len(row) > 18 and row[18] else None,
            output_run_id=row[19] if len(row) > 19 else None,
        )

    # ------------------------------------------------------------------
    # CAO session registry
    # ------------------------------------------------------------------

    async def create_cao_session(
        self, terminal_id: str, run_id: str, node_name: str,
        session_name: str | None = None,
    ) -> None:
        """Persist an active CAO session."""
        db = await self._ensure_initialized()
        await db.execute(
            "INSERT INTO cao_sessions "
            "(terminal_id, run_id, node_name, started_at, status, session_name) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (terminal_id, run_id, node_name,
             datetime.now(UTC).isoformat(), "active", session_name),
        )
        await db.commit()

    async def complete_cao_session(self, terminal_id: str) -> None:
        """Mark session as completed (soft delete)."""
        db = await self._ensure_initialized()
        await db.execute(
            "UPDATE cao_sessions SET status = 'completed', completed_at = datetime('now') "
            "WHERE terminal_id = ?",
            (terminal_id,),
        )
        await db.commit()

    async def get_cao_sessions(
        self, status: str | None = None,
    ) -> list[dict[str, str]]:
        """List CAO sessions, optionally filtered by status."""
        db = await self._ensure_initialized()
        if status:
            cursor = await db.execute(
                "SELECT terminal_id, run_id, node_name, started_at, status, session_name "
                "FROM cao_sessions WHERE status = ?",
                (status,),
            )
        else:
            cursor = await db.execute(
                "SELECT terminal_id, run_id, node_name, started_at, status, session_name "
                "FROM cao_sessions",
            )
        rows = await cursor.fetchall()
        return [
            {
                "terminal_id": r[0],
                "run_id": r[1],
                "node_name": r[2],
                "started_at": r[3],
                "status": r[4],
                "session_name": r[5],
            }
            for r in rows
        ]

    async def get_orphaned_cao_sessions(self) -> list[dict[str, str]]:
        """Return sessions with status 'orphaned'."""
        return await self.get_cao_sessions(status="orphaned")

    async def mark_cao_sessions_orphaned(self, terminal_ids: list[str]) -> None:
        """Mark active sessions as orphaned (crash recovery)."""
        if not terminal_ids:
            return
        db = await self._ensure_initialized()
        ph = ",".join("?" for _ in terminal_ids)
        await db.execute(
            "UPDATE cao_sessions SET status = 'orphaned' WHERE terminal_id IN (" + ph + ")",
            terminal_ids,
        )
        await db.commit()

    async def delete_cao_session(self, terminal_id: str) -> bool:
        """Delete a session by terminal_id. Returns True if deleted."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "DELETE FROM cao_sessions WHERE terminal_id = ?", (terminal_id,),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def store_workflow_snapshot(self, content: str, version: int) -> str:
        """Store workflow YAML content, deduplicated by SHA256 hash. Returns hash."""
        db = await self._ensure_initialized()
        content_hash = hashlib.sha256(content.encode()).hexdigest()
        await db.execute(
            """INSERT OR IGNORE INTO workflow_snapshots (hash, content, version, created_at)
               VALUES (?, ?, ?, ?)""",
            (content_hash, content, version, datetime.now(UTC).isoformat()),
        )
        await db.commit()
        return content_hash

    async def get_workflow_snapshot(self, content_hash: str) -> dict[str, Any] | None:
        """Retrieve a workflow snapshot by hash."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT hash, content, version, created_at FROM workflow_snapshots WHERE hash = ?",
            (content_hash,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {"hash": row[0], "content": row[1], "version": row[2], "created_at": row[3]}

    # ------------------------------------------------------------------
    # Node cache
    # ------------------------------------------------------------------

    async def get_cache_entry(self, cache_key: str) -> CacheEntry | None:
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT cache_key, run_id, node_id, artifact_ids, saved_cost, created_at"
            " FROM cache_entries WHERE cache_key = ?",
            (cache_key,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return CacheEntry(
            cache_key=row[0], run_id=row[1], node_id=row[2],
            artifact_ids=json.loads(row[3]), saved_cost=float(row[4] or 0.0),
            created_at=datetime.fromisoformat(row[5]),
        )

    async def put_cache_entry(self, entry: CacheEntry) -> None:
        db = await self._ensure_initialized()
        await db.execute(
            "INSERT OR REPLACE INTO cache_entries"
            " (cache_key, run_id, node_id, artifact_ids, saved_cost, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                entry.cache_key, entry.run_id, entry.node_id,
                json.dumps(entry.artifact_ids), entry.saved_cost,
                entry.created_at.isoformat(),
            ),
        )
        await db.commit()

    async def count_cache_entries(self) -> int:
        db = await self._ensure_initialized()
        cursor = await db.execute("SELECT COUNT(*) FROM cache_entries")
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def clear_cache_entries(self, older_than_days: float | None = None) -> int:
        db = await self._ensure_initialized()
        if older_than_days is None:
            cursor = await db.execute("DELETE FROM cache_entries")
        else:
            from datetime import timedelta

            cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()
            cursor = await db.execute(
                "DELETE FROM cache_entries WHERE created_at < ?", (cutoff,),
            )
        await db.commit()
        return cursor.rowcount if cursor.rowcount is not None else 0


    # ------------------------------------------------------------------
    # Eval baselines and results
    # ------------------------------------------------------------------

    async def set_baseline(
        self, suite_name: str, case_id: str, run_id: str,
    ) -> None:
        """Upsert blessed baseline for (suite_name, case_id)."""
        db = await self._ensure_initialized()
        await db.execute(
            """INSERT INTO eval_baselines (suite_name, case_id, run_id, blessed_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(suite_name, case_id) DO UPDATE
               SET run_id = excluded.run_id, blessed_at = excluded.blessed_at""",
            (suite_name, case_id, run_id, datetime.now(UTC).isoformat()),
        )
        await db.commit()

    async def get_baselines(self, suite_name: str) -> dict[str, str]:
        """Return {case_id: run_id} for all baselines in a suite."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT case_id, run_id FROM eval_baselines WHERE suite_name = ?",
            (suite_name,),
        )
        rows = await cursor.fetchall()
        return {row[0]: row[1] for row in rows}

    async def save_eval_result(self, result: Any) -> str:
        """Persist an EvalResult model instance; returns its generated id."""
        import uuid
        result_id = "eval_" + uuid.uuid4().hex[:12]
        db = await self._ensure_initialized()
        if hasattr(result, "model_dump_json"):
            payload = result.model_dump_json()
        else:
            payload = json.dumps(result)
        suite_name = getattr(result, "suite_name", "")
        suite_path = getattr(result, "suite_path", None)
        executed_at = getattr(result, "executed_at", datetime.now(UTC))
        if hasattr(executed_at, "isoformat"):
            executed_at = executed_at.isoformat()
        await db.execute(
            """INSERT INTO eval_results (id, suite_name, suite_path, executed_at, payload)
               VALUES (?, ?, ?, ?, ?)""",
            (result_id, suite_name, suite_path, executed_at, payload),
        )
        await db.commit()
        return result_id

    async def list_eval_results(
        self, limit: int = 50, suite_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recent eval results (summary dicts), newest first."""
        db = await self._ensure_initialized()
        if suite_name:
            cursor = await db.execute(
                "SELECT id, suite_name, suite_path, executed_at, payload "
                "FROM eval_results WHERE suite_name = ? "
                "ORDER BY executed_at DESC LIMIT ?",
                (suite_name, limit),
            )
        else:
            cursor = await db.execute(
                "SELECT id, suite_name, suite_path, executed_at, payload "
                "FROM eval_results ORDER BY executed_at DESC LIMIT ?",
                (limit,),
            )
        rows = await cursor.fetchall()
        return [
            {
                "id": row[0],
                "suite_name": row[1],
                "suite_path": row[2],
                "executed_at": row[3],
                "payload": _parse_stored(row[0], row[4], dict),
            }
            for row in rows
        ]

    async def get_eval_result(self, result_id: str) -> dict[str, Any] | None:
        """Retrieve a single eval result payload by id."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT id, suite_name, suite_path, executed_at, payload "
            "FROM eval_results WHERE id = ?",
            (result_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "suite_name": row[1],
            "suite_path": row[2],
            "executed_at": row[3],
            "payload": _parse_stored(row[0], row[4], dict),
        }

    async def save_calibration_report(
        self, report: dict[str, Any], items: list[dict[str, Any]],
    ) -> str:
        """Persist a judge calibration report and the outputs it judged (#180)."""
        db = await self._ensure_initialized()
        import uuid
        report_id = "cal_" + uuid.uuid4().hex[:12]
        await db.execute(
            "INSERT INTO calibration_reports (id, name, executed_at, report, items) "
            "VALUES (?, ?, ?, ?, ?)",
            (report_id, report["name"], datetime.now(UTC).isoformat(),
             json.dumps(report), json.dumps(items)),
        )
        await db.commit()
        return report_id

    async def list_calibration_reports(self, limit: int = 50) -> list[dict[str, Any]]:
        """Recent reports without the judged outputs, newest first."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT id, name, executed_at, report FROM calibration_reports "
            "ORDER BY executed_at DESC LIMIT ?", (limit,),
        )
        return [
            {"id": row[0], "name": row[1], "executed_at": row[2],
             "report": _parse_stored(row[0], row[3], dict)}
            for row in await cursor.fetchall()
        ]

    async def get_calibration_report(self, report_id: str) -> dict[str, Any] | None:
        """One report with the outputs it judged."""
        db = await self._ensure_initialized()
        cursor = await db.execute(
            "SELECT id, name, executed_at, report, items FROM calibration_reports "
            "WHERE id = ?", (report_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "id": row[0], "name": row[1], "executed_at": row[2],
            "report": _parse_stored(row[0], row[3], dict),
            "items": _parse_stored(row[0], row[4], list),
        }


def _parse_stored(row_id: str, raw: Any, kind: type) -> Any:
    """A stored JSON document of the type *kind*; None when the row is damaged (#177).

    One bad row must not hide the others, so it is reported, not raised.
    """
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        logger.warning("Stored result %s cannot be read: %s", row_id, exc)
        return None
    if not isinstance(value, kind):
        logger.warning("Stored result %s cannot be read: not a JSON %s", row_id, kind.__name__)
        return None
    return value


__all__ = ["SqliteExecutionStore"]
