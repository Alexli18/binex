"""#179: GET /eval/compare returns what `binex eval compare --json` prints.

Both read the same SQLite file through their own default stores.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.eval.models import EvalCaseResult, EvalResult, EvalTrialResult
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.server import create_app

START = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path))
    return tmp_path / "binex.db"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _case(case_id: str, verdict: str, trials: int = 1) -> EvalCaseResult:
    outcome = "fail" if verdict == "fail" else "pass"
    return EvalCaseResult(
        case_id=case_id, verdict=verdict, run_id=f"run_{case_id}",
        trials=[EvalTrialResult(trial=n, outcome=outcome) for n in range(1, trials + 1)],
    )


def _result(day: int, verdicts: dict[str, str], suite: str = "s", trials: int = 1) -> EvalResult:
    values = list(verdicts.values())
    return EvalResult(
        suite_name=suite, suite_path="/s.yaml", executed_at=START + timedelta(days=day),
        total=len(values), passed=values.count("pass"), failed=values.count("fail"),
        no_baseline=values.count("no_baseline"), total_cost=0.0, trials=trials,
        cases=[_case(cid, verdict, trials) for cid, verdict in verdicts.items()],
    )


async def _save(db: Path, *results: EvalResult) -> list[str]:
    store = SqliteExecutionStore(str(db))
    try:
        return [await store.save_eval_result(r) for r in results]
    finally:
        await store.close()


def _rewrite_payload(db: Path, result_id: str, change) -> None:
    con = sqlite3.connect(db)
    try:
        (text,) = con.execute(
            "SELECT payload FROM eval_results WHERE id = ?", (result_id,)).fetchone()
        con.execute("UPDATE eval_results SET payload = ? WHERE id = ?", (change(text), result_id))
        con.commit()
    finally:
        con.close()


def _without_trials(text: str) -> str:
    """The payload as written before trials (#151) and intervals (#153) existed."""
    old = json.loads(text)
    for key in ("trials", "min_pass_rate", "total_trials", "error_trials", "reliability",
                "pass_rate_ci", "trials_passed", "trials_pass_rate_ci"):
        old.pop(key, None)
    for case in old["cases"]:
        for key in ("trials", "pass_rate", "pass_rate_ci"):
            case.pop(key, None)
    return json.dumps(old)


async def _cli_json(a: str, b: str) -> dict:
    # The command runs its own event loop, so it needs its own thread.
    result = await asyncio.to_thread(CliRunner().invoke, cli, ["eval", "compare", a, b, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


async def _compare(client: httpx.AsyncClient, a: str, b: str) -> httpx.Response:
    return await client.get("/api/v1/eval/compare", params={"a": a, "b": b})


@pytest.mark.parametrize("trials, old_a", [(1, False), (3, False), (3, True)])
async def test_same_numbers_as_the_cli(client, db, trials: int, old_a: bool) -> None:
    a, b = await _save(
        db,
        _result(0, {"c1": "pass", "c2": "pass", "c3": "no_baseline", "c4": "fail",
                    "gone": "pass"}),
        _result(1, {"c1": "pass", "c2": "fail", "c3": "fail", "c4": "pass", "new": "fail"},
                trials=trials),
    )
    if old_a:
        _rewrite_payload(db, a, _without_trials)

    resp = await _compare(client, a, b)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == await _cli_json(a, b)
    assert (body["a"]["id"], body["b"]["id"]) == (a, b)
    assert body["pass_to_fail"] == ["c2", "c3"]
    assert body["fail_to_pass"] == ["c4"]
    assert (body["only_in_a"], body["only_in_b"]) == (["gone"], ["new"])
    assert (body["a"]["passed"], body["b"]["passed"]) == (4, 2)
    assert body["a"]["pass_rate_ci"] == pytest.approx([0.3755, 0.9638], abs=1e-4)  # 4/5
    assert body["p_value"] == pytest.approx(1.0)
    assert body["significant"] is False


async def test_a_shown_difference(client, db) -> None:
    ids = [f"c{n}" for n in range(6)]
    a, b = await _save(db, _result(0, dict.fromkeys(ids, "pass")),
                       _result(1, dict.fromkeys(ids, "fail")))
    body = (await _compare(client, a, b)).json()
    assert body == await _cli_json(a, b)
    assert body["p_value"] == pytest.approx(0.03125)  # 2 / 2**6
    assert body["significant"] is True


async def test_unknown_id_is_404(client, db) -> None:
    (a,) = await _save(db, _result(0, {"c1": "pass"}))
    for unknown in ("eval_nope", "latest"):  # aliases are a CLI feature
        resp = await _compare(client, a, unknown)
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "eval_result_not_found"
        assert unknown in resp.json()["error"]


async def test_different_suites_are_refused(client, db) -> None:
    a, b = await _save(db, _result(0, {"c1": "pass"}), _result(1, {"c1": "pass"}, suite="other"))
    resp = await _compare(client, a, b)
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "eval_suite_mismatch"
    assert "'s' vs 'other'" in resp.json()["error"]


async def test_damaged_row_is_named(client, db) -> None:
    a, b = await _save(db, _result(0, {"c1": "pass"}), _result(1, {"c1": "pass"}))
    _rewrite_payload(db, b, lambda _: "{broken")
    resp = await _compare(client, a, b)
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "eval_result_unreadable"
    assert b in resp.json()["error"]


async def test_both_ids_are_required(client, db) -> None:
    assert (await client.get("/api/v1/eval/compare", params={"a": "x"})).status_code == 422
