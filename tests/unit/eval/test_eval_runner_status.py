"""Regression tests: suite verdict honours run status; total_cost is real cost."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from binex.eval.models import EvalCase, EvalCaseResult, EvalSuite
from binex.eval.runner import run_suite
from binex.models.execution import RunSummary
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore


def _suite() -> EvalSuite:
    return EvalSuite(name="s", workflow="wf.yaml", cases=[EvalCase(id="c1")])


async def _fake_case_run(status: str, cost: float, es: InMemoryExecutionStore):
    """Patch target for Orchestrator.run_workflow: store and return a summary."""
    summary = RunSummary(
        run_id=f"run_{status}", workflow_name="wf", status=status,
        total_nodes=1, total_cost=cost,
    )
    await es.create_run(summary)
    return summary


async def _run(status: str, cost: float, baseline: bool) -> tuple:
    es, ats = InMemoryExecutionStore(), InMemoryArtifactStore()
    if baseline:
        base = RunSummary(run_id="base", workflow_name="wf", status="completed",
                          total_nodes=1, total_cost=cost)
        await es.create_run(base)
        await es.set_baseline("s", "c1", "base")

    async def run_workflow(self, spec):
        return await _fake_case_run(status, cost, es)

    with patch("binex.eval.runner.load_workflow") as lw, \
         patch("binex.cli.adapter_registry.register_workflow_adapters"), \
         patch("binex.runtime.orchestrator.Orchestrator.run_workflow", run_workflow):
        lw.return_value.nodes = {}
        result = await run_suite(_suite(), exec_store=es, art_store=ats)
    return result, result.cases[0]


@pytest.mark.asyncio
async def test_failed_run_fails_even_with_baseline_and_no_thresholds():
    _, case = await _run("failed", 0.0, baseline=True)
    assert isinstance(case, EvalCaseResult)
    assert case.verdict == "fail"
    assert case.error and "failed" in case.error


@pytest.mark.asyncio
async def test_failed_run_without_baseline_is_fail_not_no_baseline():
    _, case = await _run("over_budget", 0.0, baseline=False)
    assert case.verdict == "fail"


@pytest.mark.asyncio
async def test_completed_run_with_baseline_passes():
    _, case = await _run("completed", 0.0, baseline=True)
    assert case.verdict == "pass"


@pytest.mark.asyncio
async def test_total_cost_is_sum_of_actual_run_costs():
    result, case = await _run("completed", 0.25, baseline=True)
    assert case.cost == pytest.approx(0.25)
    assert result.total_cost == pytest.approx(0.25)
