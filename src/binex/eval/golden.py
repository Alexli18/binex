"""`binex eval golden` runner — run a workflow and gate on assertions + baseline diff.

Combines two regression signals into one pass/fail verdict:

* the run's own status (a failed node — including one that failed an assertion —
  fails the eval), and
* a diff against a stored "golden" run, where divergence beyond configured
  thresholds fails the eval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from binex.eval.models import EvalThresholds, threshold_violations


class EvalError(Exception):
    """Raised for setup problems (invalid workflow, missing baseline run)."""


def strict_thresholds() -> EvalThresholds:
    """Golden-run default: any content change is a regression."""
    return EvalThresholds(min_similarity=1.0)


@dataclass
class EvalReport:
    """Outcome of an eval run."""

    run_id: str
    run_status: str
    node_errors: list[tuple[str, str]] = field(default_factory=list)
    baseline_run_id: str | None = None
    diff: dict[str, Any] | None = None
    divergences: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.run_status == "completed" and not self.divergences


def check_divergences(
    diff: dict[str, Any], thresholds: EvalThresholds,
) -> list[str]:
    """List the ways a diff exceeds the thresholds (empty = within tolerance)."""
    summary = diff["summary"]
    out = threshold_violations(
        thresholds,
        similarity=summary.get("content_similarity", 1.0),
        cost_delta=summary.get("cost_delta", 0.0),
        latency_delta_ms=summary.get("latency_delta_ms", 0.0),
    )

    for step in diff["steps"]:
        if step["status_changed"]:
            out.append(
                f"node '{step['task_id']}' status "
                f"{step['status_a']} -> {step['status_b']}"
            )

    return out


async def run_eval(
    workflow_file: str,
    *,
    user_vars: dict[str, str] | None = None,
    baseline: str | None = None,
    thresholds: EvalThresholds | None = None,
    gateway_url: str | None = None,
) -> EvalReport:
    """Run a workflow and produce an :class:`EvalReport`."""
    from binex.cli import get_stores
    from binex.cli.adapter_registry import register_workflow_adapters
    from binex.plugins import PluginRegistry
    from binex.runtime.orchestrator import Orchestrator
    from binex.trace.diff import diff_runs
    from binex.workflow_spec.loader import load_workflow
    from binex.workflow_spec.validator import validate_workflow

    thresholds = thresholds or strict_thresholds()
    try:
        spec = load_workflow(workflow_file, user_vars=user_vars or {})
    except (ValueError, OSError) as exc:
        raise EvalError(str(exc)) from exc

    validation_errors = validate_workflow(spec)
    if validation_errors:
        raise EvalError("; ".join(validation_errors))

    exec_store, art_store = get_stores()
    try:
        if baseline is not None and await exec_store.get_run(baseline) is None:
            raise EvalError(f"baseline run '{baseline}' not found")

        # An eval gate runs unattended (CI, bisect): never prompt.
        orch = Orchestrator(
            artifact_store=art_store, execution_store=exec_store, interactive=False,
        )
        registry = PluginRegistry()
        registry.discover()
        try:
            register_workflow_adapters(
                orch.dispatcher, spec, gateway_url=gateway_url,
                plugin_registry=registry,
            )
        except (ValueError, ImportError) as exc:
            raise EvalError(str(exc)) from exc

        summary = await orch.run_workflow(spec)
        records = await exec_store.list_records(summary.run_id)
        node_errors = [(r.task_id, r.error) for r in records if r.error]

        diff: dict[str, Any] | None = None
        divergences: list[str] = []
        if baseline is not None:
            diff = await diff_runs(exec_store, art_store, baseline, summary.run_id)
            divergences = check_divergences(diff, thresholds)

        return EvalReport(
            run_id=summary.run_id,
            run_status=summary.status,
            node_errors=node_errors,
            baseline_run_id=baseline,
            diff=diff,
            divergences=divergences,
        )
    finally:
        await exec_store.close()


__all__ = [
    "EvalError",
    "EvalReport",
    "EvalThresholds",
    "check_divergences",
    "run_eval",
]
