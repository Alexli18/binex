"""Suite runner — executes all cases through the orchestrator non-interactively."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from binex.adapters.scripted_input import ScriptedInputAdapter
from binex.eval.compare import compare_case
from binex.eval.models import (
    EvalCase,
    EvalCaseResult,
    EvalResult,
    EvalSuite,
    EvalTrialResult,
    TrialOutcome,
)
from binex.eval.reliability import reliability_table
from binex.eval.stats import wilson_interval
from binex.eval.suite_asserts import evaluate_asserts
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore
from binex.workflow_spec.loader import load_workflow

if TYPE_CHECKING:
    from binex.plugins import PluginRegistry


async def run_suite(
    suite: EvalSuite,
    *,
    parallel: int = 1,
    exec_store: ExecutionStore,
    art_store: ArtifactStore,
    trials: int = 1,
    min_pass_rate: float = 1.0,
) -> EvalResult:
    """Execute all cases in the suite and return an EvalResult.

    With ``trials > 1`` (#151) every case runs that many times, each trial a
    separate run with the node cache off; a case passes when its pass rate is at
    least ``min_pass_rate``. ``parallel`` bounds concurrent runs across all
    cases and trials.
    """
    if trials < 1:
        raise ValueError("trials must be >= 1")
    if not 0.0 <= min_pass_rate <= 1.0:
        raise ValueError("min_pass_rate must be between 0 and 1")
    from binex.plugins import PluginRegistry

    plugins = PluginRegistry()
    plugins.discover()
    sem = asyncio.Semaphore(max(1, parallel))

    async def _run_trial(case: EvalCase) -> EvalCaseResult:
        async with sem:
            return await _execute_case(
                case, suite, exec_store, art_store, plugins, no_cache=trials > 1,
            )

    started_at = datetime.now(UTC)
    runs = await asyncio.gather(*[
        _run_trial(case) for case in suite.cases for _ in range(trials)
    ])
    case_results = [
        _aggregate_case(case, list(runs[i * trials:(i + 1) * trials]), min_pass_rate)
        for i, case in enumerate(suite.cases)
    ]

    total = len(case_results)
    total_trials = sum(len(r.trials) for r in case_results)
    trials_passed = sum(1 for r in case_results for t in r.trials if t.outcome == "pass")
    passed = sum(1 for r in case_results if r.verdict == "pass")
    failed = sum(1 for r in case_results if r.verdict == "fail")
    no_baseline = sum(1 for r in case_results if r.verdict == "no_baseline")
    total_cost = sum(r.cost or 0.0 for r in case_results)
    judge_cost = sum(r.judge_cost or 0.0 for r in case_results)

    result = EvalResult(
        suite_name=suite.name,
        suite_path=suite.workflow,
        executed_at=started_at,
        total=total,
        passed=passed,
        failed=failed,
        no_baseline=no_baseline,
        total_cost=total_cost,
        judge_cost=judge_cost,
        cases=list(case_results),
        trials=trials,
        min_pass_rate=min_pass_rate,
        total_trials=total_trials,
        error_trials=sum(
            1 for r in case_results for t in r.trials if t.outcome == "error"
        ),
        pass_rate_ci=(
            list(wilson_interval(total - failed, total)) if total else None
        ),
        trials_passed=trials_passed,
        trials_pass_rate_ci=(
            list(wilson_interval(trials_passed, total_trials))
            if trials > 1 and total_trials else None
        ),
        reliability=(
            reliability_table(
                [(len(r.trials), sum(t.outcome == "pass" for t in r.trials))
                 for r in case_results],
                trials,
            ) if trials > 1 else []
        ),
    )

    await exec_store.save_eval_result(result)
    return result


def trial_outcome(run: EvalCaseResult) -> TrialOutcome:
    """Classify one run of a case; errors are kept apart from failures (#151)."""
    statuses = {a.status for a in run.assert_results}
    if run.run_id is None or "error" in statuses:
        return "error"
    if run.verdict != "fail":
        return "pass"
    if "failed" in statuses or run.violated_thresholds or run.error:
        return "fail"
    if "unknown" in statuses:
        return "unknown"
    return "fail"


def _aggregate_case(
    case: EvalCase, runs: list[EvalCaseResult], min_pass_rate: float,
) -> EvalCaseResult:
    """Fold a case's trial runs into one case result."""
    trials = [
        EvalTrialResult(
            trial=i,
            outcome=trial_outcome(r),
            run_id=r.run_id,
            similarity=r.similarity,
            cost=r.cost,
            judge_cost=r.judge_cost,
            cost_delta=r.cost_delta,
            latency_delta_ms=r.latency_delta_ms,
            violated_thresholds=r.violated_thresholds,
            assert_results=r.assert_results,
            error=r.error,
        )
        for i, r in enumerate(runs, start=1)
    ]
    last = runs[-1]
    passed = sum(t.outcome == "pass" for t in trials)
    pass_rate = passed / len(trials)
    if len(runs) == 1:
        verdict = last.verdict  # one trial: exactly the pre-#151 verdict
    elif pass_rate >= min_pass_rate:
        verdict = "pass" if last.baseline_run_id else "no_baseline"
    else:
        verdict = "fail"
    return last.model_copy(update={
        "verdict": verdict,
        "cost": sum(r.cost or 0.0 for r in runs),
        "judge_cost": sum(r.judge_cost or 0.0 for r in runs),
        "trials": trials,
        "pass_rate": pass_rate,
        "pass_rate_ci": (
            list(wilson_interval(passed, len(trials))) if len(trials) > 1 else None
        ),
    })


async def _execute_case(
    case: EvalCase,
    suite: EvalSuite,
    exec_store: ExecutionStore,
    art_store: ArtifactStore,
    plugins: PluginRegistry,
    *,
    no_cache: bool = False,
) -> EvalCaseResult:
    """Run a single eval case through the orchestrator and evaluate its results."""
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.runtime.orchestrator import Orchestrator

    try:
        spec = load_workflow(suite.workflow, user_vars=case.inputs)
    except Exception as exc:
        return EvalCaseResult(
            case_id=case.id,
            verdict="fail",
            error=f"Failed to load workflow: {exc}",
        )

    orch = Orchestrator(art_store, exec_store, interactive=False, no_cache=no_cache)

    try:
        # Register non-human adapters first
        register_workflow_adapters(
            orch.dispatcher,
            spec,
            workflow_dir=str(Path(suite.workflow).parent),
            plugin_registry=plugins,
        )

        # Override human:// nodes with ScriptedInputAdapter
        scripted = ScriptedInputAdapter(case.inputs)
        for node in spec.nodes.values():
            if node.agent.startswith("human://"):
                orch.dispatcher.register_adapter(node.agent, scripted)

        summary = await orch.run_workflow(spec)
    except Exception as exc:
        return EvalCaseResult(
            case_id=case.id,
            verdict="fail",
            error=str(exc),
        )

    run_id = summary.run_id

    # Tag the run with eval metadata
    summary.eval_suite_id = suite.name
    summary.eval_case_id = case.id
    await exec_store.update_run(summary)

    # Look up baseline
    baselines = await exec_store.get_baselines(suite.name)
    baseline_run_id = baselines.get(case.id)

    # Compare against baseline
    case_result = await compare_case(
        case, run_id, baseline_run_id, suite.thresholds, exec_store, art_store
    )

    # Evaluate asserts. llm_judge spend goes into this case's run and is
    # checked against the workflow's budget (#147).
    ledger = None
    if any(a.type == "llm_judge" for a in case.asserts):
        from binex.eval.judge_ledger import JudgeLedger

        ledger = JudgeLedger(exec_store, run_id, spec.budget)
    assert_results = await evaluate_asserts(
        case, run_id, exec_store, art_store, ledger=ledger, cwd=suite.suite_dir,
    )
    if ledger is not None and ledger.calls:
        summary.total_cost += ledger.spent
        await exec_store.update_run(summary)
    judge_cost = (await exec_store.get_run_cost_summary(run_id)).judge_cost
    any_assert_failed = any(r.status != "passed" for r in assert_results)

    # Merge assert results into case result
    final_verdict = case_result.verdict
    if any_assert_failed and final_verdict != "fail":
        final_verdict = "fail"

    # A run that did not complete is a failure on its own, whatever the
    # baseline comparison says — with no thresholds set, an identical-looking
    # partial run would otherwise pass the gate.
    error = case_result.error
    if summary.status != "completed":
        final_verdict = "fail"
        status_error = f"run {summary.status}"
        error = f"{status_error}; {error}" if error else status_error

    return EvalCaseResult(
        case_id=case.id,
        verdict=final_verdict,
        run_id=run_id,
        baseline_run_id=baseline_run_id,
        similarity=case_result.similarity,
        cost=summary.total_cost,
        judge_cost=judge_cost,
        cost_delta=case_result.cost_delta,
        latency_delta_ms=case_result.latency_delta_ms,
        violated_thresholds=case_result.violated_thresholds,
        assert_results=assert_results,
        error=error,
    )
