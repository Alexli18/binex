"""#147 end to end: judge spend is recorded, totalled and budgeted.

The orchestrator, judge and stores are real. litellm.acompletion is the real
function with ``mock_response``, so tokens and cost are litellm's own.
"""

from __future__ import annotations

from unittest.mock import patch

import litellm
import pytest

from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.models.task import TaskNode
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore

_real_acompletion = litellm.acompletion


def _judge_says(text: str):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return await _real_acompletion(**kwargs, mock_response=text)

    return fake, calls


def _orch() -> Orchestrator:
    async def handler(task: TaskNode, inputs: list[Artifact]) -> list[Artifact]:
        return [Artifact(
            id=f"art_{task.node_id}", run_id=task.run_id, type="result",
            content="a polite answer",
            lineage=Lineage(produced_by=task.node_id, derived_from=[]),
        )]

    orch = Orchestrator(
        artifact_store=InMemoryArtifactStore(), execution_store=InMemoryExecutionStore(),
    )
    orch.dispatcher.register_adapter("local://echo", LocalPythonAdapter(handler=handler))
    return orch


def _wf(budget: dict | None = None, *, cost_max: float | None = None) -> dict:
    assertion: dict = {"name": "polite", "judge": "must be polite",
                       "judge_model": "gpt-4o-mini"}
    if cost_max is not None:
        assertion["cost_max"] = cost_max
    wf: dict = {
        "name": "judged",
        "nodes": {
            "n1": {"agent": "local://echo", "outputs": ["result"], "assertions": [assertion]},
            "n2": {"agent": "local://echo", "outputs": ["final"], "depends_on": ["n1"]},
        },
    }
    if budget is not None:
        wf["budget"] = budget
    return wf


@pytest.mark.asyncio
async def test_judge_spend_is_recorded_and_in_the_run_total() -> None:
    orch = _orch()
    fake, calls = _judge_says("PASS: polite")
    with patch("litellm.acompletion", fake):
        summary = await orch.run_workflow(_wf())

    assert summary.status == "completed" and len(calls) == 1
    store = orch.execution_store
    [rec] = [r for r in await store.list_costs(summary.run_id) if r.source == "judge"]
    assert rec.task_id == "n1::judge" and rec.model == "gpt-4o-mini" and rec.cost > 0

    cost = await store.get_run_cost_summary(summary.run_id)
    assert cost.judge_cost == pytest.approx(rec.cost)
    assert "n1::judge" not in cost.node_costs
    assert summary.total_cost == pytest.approx(cost.total_cost)
    assert summary.total_cost >= rec.cost


@pytest.mark.asyncio
async def test_judge_spend_does_not_count_toward_the_nodes_cost_max() -> None:
    """cost_max: 0 on n1 holds: n1 itself spent nothing, only its judge did."""
    orch = _orch()
    fake, _ = _judge_says("PASS: polite")
    with patch("litellm.acompletion", fake):
        summary = await orch.run_workflow(_wf(cost_max=0.0))
    assert summary.status == "completed"


@pytest.mark.asyncio
async def test_stop_budget_skips_a_judge_that_would_exceed_it() -> None:
    orch = _orch()
    fake, calls = _judge_says("PASS: polite")
    # Far below one gpt-4o-mini judge call.
    with patch("litellm.acompletion", fake):
        summary = await orch.run_workflow(_wf({"max_cost": 1e-9, "policy": "stop"}))

    assert calls == []  # the judge was never called
    assert summary.status == "over_budget"
    assert summary.completed_nodes == 0  # n1 blocked, n2 never ran
    records = await orch.execution_store.list_records(summary.run_id)
    [err] = [r.error for r in records if r.task_id == "n1"]
    assert err.startswith("assertion error: polite: [error] judge error: judge skipped:")
    assert "would exceed budget" in err


@pytest.mark.asyncio
async def test_warn_budget_calls_the_judge_anyway() -> None:
    orch = _orch()
    fake, calls = _judge_says("PASS: polite")
    with patch("litellm.acompletion", fake):
        summary = await orch.run_workflow(_wf({"max_cost": 1e-9, "policy": "warn"}))

    assert len(calls) == 1
    assert summary.completed_nodes == 2
    assert summary.total_cost > 1e-9


# ---------------------------------------------------------------------------
# Public entry points: `binex run` then `binex cost show`, real SQLite store.
# ---------------------------------------------------------------------------

def _cli_workflow(tmp_path, budget: str = "") -> str:
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: judged\n"
        + budget
        + "nodes:\n"
        "  n1:\n"
        '    agent: "local://echo"\n'
        "    outputs: [result]\n"
        "    assertions:\n"
        "      - name: polite\n"
        '        judge: "must be polite"\n'
        "        judge_model: gpt-4o-mini\n"
    )
    return str(wf)


def _run_id_of(store_dir) -> str:
    import sqlite3

    with sqlite3.connect(store_dir / "binex.db") as con:
        (run_id,) = con.execute("SELECT run_id FROM runs").fetchone()
    return run_id


def test_cli_cost_show_lists_judge_spend(tmp_path, monkeypatch) -> None:
    import json

    from click.testing import CliRunner

    from binex.cli.main import cli

    store_dir = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(store_dir))
    fake, _ = _judge_says("PASS: polite")
    runner = CliRunner()
    with patch("litellm.acompletion", fake):
        assert runner.invoke(cli, ["run", _cli_workflow(tmp_path)]).exit_code == 0
    run_id = _run_id_of(store_dir)

    with patch("binex.cli.has_rich", return_value=False):
        plain = runner.invoke(cli, ["cost", "show", run_id])
    assert plain.exit_code == 0, plain.output
    assert "Judge: $0.0000" in plain.output and "(1 call;" in plain.output
    assert "Judge: $0.000000 " not in plain.output  # tiny spend still visible
    assert "n1::judge" not in plain.output  # not listed as a node

    data = json.loads(runner.invoke(cli, ["cost", "show", run_id, "--json"]).output)
    assert data["judge_cost"] > 0
    assert data["total_cost"] == pytest.approx(
        data["judge_cost"] + sum(n["cost"] for n in data["nodes"] if n["source"] != "judge")
    )
    assert [n["task_id"] for n in data["nodes"] if n["source"] == "judge"] == ["n1::judge"]


def test_cli_run_stop_budget_skips_judge(tmp_path, monkeypatch) -> None:
    import sqlite3

    from click.testing import CliRunner

    from binex.cli.main import cli

    store_dir = tmp_path / "store"
    monkeypatch.setenv("BINEX_STORE_PATH", str(store_dir))
    fake, calls = _judge_says("PASS: polite")
    wf = _cli_workflow(tmp_path, budget="budget:\n  max_cost: 0.000000001\n  policy: stop\n")
    with patch("litellm.acompletion", fake):
        result = CliRunner().invoke(cli, ["run", wf])

    assert calls == []
    assert result.exit_code != 0, result.output
    with sqlite3.connect(store_dir / "binex.db") as con:
        (status,) = con.execute("SELECT status FROM runs").fetchone()
        (error,) = con.execute(
            "SELECT error FROM execution_records WHERE task_id = 'n1'").fetchone()
    assert status == "over_budget"
    assert "judge skipped: would exceed budget" in error
