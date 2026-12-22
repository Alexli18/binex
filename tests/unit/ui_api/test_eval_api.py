"""Eval REST API over HTTP on a real SQLite store.

No store method is patched here: a hand-made row that the store never returns
is how the page came to fail on every stored execution (#177).
"""

from __future__ import annotations

import sqlite3
from unittest.mock import patch

import pytest

from binex.eval.models import AssertResult, EvalCaseResult, EvalResult
from binex.stores.backends.memory import InMemoryArtifactStore
from binex.stores.backends.sqlite import SqliteExecutionStore


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "binex.db")


@pytest.fixture(autouse=True)
def _sqlite_stores(db_path):
    """Every request opens the store anew, as the server does."""
    with patch(
        "binex.ui.api.eval._get_stores",
        side_effect=lambda: (SqliteExecutionStore(db_path), InMemoryArtifactStore()),
    ):
        yield


def _result(suite_name: str = "my-suite") -> EvalResult:
    return EvalResult(
        suite_name=suite_name,
        suite_path="/path/suite.yaml",
        total=3,
        passed=1,
        failed=1,
        no_baseline=1,
        total_cost=0.01,
        cases=[
            EvalCaseResult(case_id="c1", verdict="pass", run_id="run_a"),
            EvalCaseResult(
                case_id="c2", verdict="fail", run_id="run_b",
                assert_results=[AssertResult(
                    assert_index=0, type="contains", status="failed", reason="not found",
                )],
            ),
            EvalCaseResult(case_id="c3", verdict="no_baseline", run_id="run_c"),
        ],
    )


async def _save(db_path: str, *results: EvalResult) -> list[str]:
    store = SqliteExecutionStore(db_path)
    try:
        return [await store.save_eval_result(r) for r in results]
    finally:
        await store.close()


def _damage(db_path: str, result_id: str) -> None:
    db = sqlite3.connect(db_path)
    try:
        db.execute("UPDATE eval_results SET payload = '{broken' WHERE id = ?", (result_id,))
        db.commit()
    finally:
        db.close()


async def test_list_empty(client):
    resp = await client.get("/api/v1/eval/executions")
    assert resp.status_code == 200
    assert resp.json() == {"executions": []}


async def test_list_returns_stored_executions(client, db_path):
    result = _result()
    [result_id] = await _save(db_path, result)
    resp = await client.get("/api/v1/eval/executions")
    assert resp.status_code == 200
    assert resp.json() == {"executions": [{
        "id": result_id,
        "suite_name": "my-suite",
        "executed_at": result.executed_at.isoformat(),
        "readable": True,
        "total": 3, "passed": 1, "failed": 1, "no_baseline": 1, "total_cost": 0.01,
    }]}


async def test_list_filters_by_suite(client, db_path):
    _, other = await _save(db_path, _result(), _result("other-suite"))
    resp = await client.get("/api/v1/eval/executions", params={"suite": "other-suite"})
    assert [e["id"] for e in resp.json()["executions"]] == [other]


async def test_detail_returns_the_stored_result(client, db_path):
    result = _result()
    [result_id] = await _save(db_path, result)
    resp = await client.get(f"/api/v1/eval/executions/{result_id}")
    assert resp.status_code == 200
    assert resp.json() == {**result.model_dump(mode="json"), "id": result_id}


async def test_detail_not_found(client):
    resp = await client.get("/api/v1/eval/executions/eval_missing")
    assert resp.status_code == 404
    assert "eval_missing" in resp.json()["error"]


async def test_damaged_row_is_marked_and_the_others_still_load(client, db_path):
    good, bad = await _save(db_path, _result(), _result())
    _damage(db_path, bad)

    resp = await client.get("/api/v1/eval/executions")
    assert resp.status_code == 200
    rows = {e["id"]: e for e in resp.json()["executions"]}
    assert rows[good]["readable"] is True
    assert rows[bad]["readable"] is False
    assert rows[bad]["total"] is None  # not 0: nothing is known about it

    resp = await client.get(f"/api/v1/eval/executions/{bad}")
    assert resp.status_code == 500
    assert resp.json()["error_code"] == "eval_result_unreadable"
    assert bad in resp.json()["error"]


async def test_baselines(client, db_path):
    resp = await client.get("/api/v1/eval/baselines", params={"suite": "my-suite"})
    assert resp.json() == {"suite": "my-suite", "baselines": []}

    store = SqliteExecutionStore(db_path)
    try:
        await store.set_baseline("my-suite", "c1", "run_abc")
    finally:
        await store.close()
    resp = await client.get("/api/v1/eval/baselines", params={"suite": "my-suite"})
    assert resp.json()["baselines"] == [{"case_id": "c1", "run_id": "run_abc"}]
