"""CLI group: binex eval run|bless|baselines|golden."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import click

from binex.cli import get_stores
from binex.eval.loader import load_suite
from binex.eval.models import EvalResult
from binex.eval.runner import run_suite


def _get_stores() -> Any:
    """Create default stores. Extracted for test patching."""
    return get_stores()


@click.group("eval")
def eval_group() -> None:
    """Eval suites — run regression tests against blessed baselines."""


# ---------------------------------------------------------------------------
# binex eval run
# ---------------------------------------------------------------------------

@eval_group.command("run")
@click.argument("suite", type=click.Path(exists=False))
@click.option("--parallel", default=1, show_default=True,
              help="Number of cases to run in parallel")
@click.option("--json", "json_out", is_flag=True, help="Output as JSON")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["default", "github"], case_sensitive=False),
    default="default",
    help="Output format (default|github)",
)
@click.option("--strict-baseline", is_flag=True, help="Exit 1 if any case has no baseline")
@click.option(
    "--trials", type=click.IntRange(min=1), default=1, show_default=True,
    help="Run each case N times (separate runs, node cache off) and report "
         "pass rate, pass@k and pass^k",
)
@click.option(
    "--min-pass-rate", type=click.FloatRange(0.0, 1.0), default=1.0, show_default=True,
    help="With --trials: a case passes when at least this share of trials pass",
)
def eval_run(
    suite: str,
    parallel: int,
    json_out: bool,
    output_format: str,
    strict_baseline: bool,
    trials: int,
    min_pass_rate: float,
) -> None:
    """Run all cases in SUITE and compare against blessed baselines."""
    suite_path = Path(suite)

    # Load and validate suite — errors → exit 2
    try:
        eval_suite = load_suite(suite_path)
    except FileNotFoundError:
        click.echo(f"Error: Suite file not found: {suite}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    exec_store, art_store = _get_stores()
    try:
        result = asyncio.run(_run_async(
            eval_suite, parallel, exec_store, art_store,
            trials=trials, min_pass_rate=min_pass_rate,
        ))
    finally:
        asyncio.run(exec_store.close())

    if json_out:
        click.echo(result.model_dump_json(indent=2))
        _exit_from_result(result, strict_baseline)
        return

    _print_table(result)

    if output_format == "github":
        _print_github_annotations(result, suite_path)

    _exit_from_result(result, strict_baseline)


async def _run_async(
    eval_suite: Any,
    parallel: int,
    exec_store: Any,
    art_store: Any,
    *,
    trials: int = 1,
    min_pass_rate: float = 1.0,
) -> EvalResult:
    return await run_suite(
        eval_suite, parallel=parallel, exec_store=exec_store, art_store=art_store,
        trials=trials, min_pass_rate=min_pass_rate,
    )


def _exit_from_result(result: EvalResult, strict_baseline: bool) -> None:
    has_fail = result.failed > 0
    has_no_baseline = result.no_baseline > 0
    if has_fail or (strict_baseline and has_no_baseline):
        sys.exit(1)


def _print_table(result: EvalResult) -> None:
    click.echo(f"\nEval suite: {result.suite_name}")
    click.echo(
        f"  Total: {result.total}  Pass: {result.passed}  "
        f"Fail: {result.failed}  No baseline: {result.no_baseline}"
    )
    click.echo(f"  Cost: ${result.total_cost:.6f}  (judge ${result.judge_cost:.6f})")
    if result.pass_rate_ci is not None and result.total:
        passing = result.total - result.failed
        click.echo(
            f"  Pass rate: {passing / result.total:.0%} "
            f"(95% CI {_pct_range(result.pass_rate_ci)})"
        )
    statuses = [a.status for c in result.cases for a in c.assert_results]
    if any(st != "passed" for st in statuses):
        click.echo(
            f"  Asserts: {statuses.count('failed')} failed, "
            f"{statuses.count('error')} error, {statuses.count('unknown')} unknown"
        )
    click.echo()
    many = result.trials > 1
    if many:
        click.echo(
            f"  Trials: {result.trials} per case, "
            f"min pass rate {result.min_pass_rate:.2f}"
        )
    col_w = [20, 12, 12, 12, 12, 20]
    header = (
        f"{'Case':<{col_w[0]}} {'Verdict':<{col_w[1]}} "
        f"{'Similarity':<{col_w[2]}} {'Cost Δ':<{col_w[3]}} "
        f"{'Latency Δms':<{col_w[4]}} Failed asserts"
    )
    width = sum(col_w) + len(col_w) - 1  # row width before the trial columns
    if many:
        header = f"{header:<{width}}  {'Trials p/f/e/u':<16} {'Rate':<6}95% CI"
    click.echo(header)
    click.echo("-" * (len(header) if many else sum(col_w)))
    for case_result in result.cases:
        sim = f"{case_result.similarity:.3f}" if case_result.similarity is not None else "-"
        cost = f"{case_result.cost_delta:+.4f}" if case_result.cost_delta is not None else "-"
        lat = (
            f"{case_result.latency_delta_ms:+d}"
            if case_result.latency_delta_ms is not None
            else "-"
        )
        failed = len(
            [a for a in case_result.assert_results if a.status != "passed"]
        )
        row = (
            f"{case_result.case_id:<{col_w[0]}} "
            f"{case_result.verdict:<{col_w[1]}} "
            f"{sim:<{col_w[2]}} "
            f"{cost:<{col_w[3]}} "
            f"{lat:<{col_w[4]}} "
            f"{failed}"
        )
        if many:
            counts = "/".join(
                str(sum(t.outcome == o for t in case_result.trials))
                for o in ("pass", "fail", "error", "unknown")
            )
            rate = case_result.pass_rate or 0.0
            ci = case_result.pass_rate_ci
            ci_text = f"{ci[0]:.2f}–{ci[1]:.2f}" if ci else "-"
            row = f"{row:<{width}}  {counts:<16} {rate:<6.2f}{ci_text}"
        click.echo(row)
    click.echo()
    for case_result in result.cases:
        errors = [t.error for t in case_result.trials] or [case_result.error]
        for error in dict.fromkeys(e for e in errors if e):  # each reason once
            click.echo(f"  {case_result.case_id}: {error}")
    if many:
        _print_reliability(result)


def _pct_range(ci: list[float]) -> str:
    return f"{ci[0]:.0%}–{ci[1]:.0%}".replace("%–", "–")


def _print_reliability(result: EvalResult) -> None:
    """pass@k / pass^k table for --trials (#151)."""
    if result.trials_pass_rate_ci is not None and result.total_trials:
        click.echo(
            f"  Trials overall: {result.trials_passed}/{result.total_trials} passed "
            f"({result.trials_passed / result.total_trials:.0%}, "
            f"95% CI {_pct_range(result.trials_pass_rate_ci)})"
        )
    click.echo(f"Reliability over {result.trials} trials ({result.total} cases)")
    click.echo(f"  {'k':>3}   {'pass@k':<8} pass^k")
    for row in result.reliability:
        click.echo(f"  {int(row['k']):>3}   {row['pass_at_k']:<8.2f} {row['pass_hat_k']:.2f}")
    if result.error_trials:
        click.echo(
            f"  errors: {result.error_trials} of {result.total_trials} trials "
            "(counted as not passed)"
        )
    click.echo()


def _print_github_annotations(result: EvalResult, suite_path: Path) -> None:
    for case_result in result.cases:
        if case_result.verdict == "fail":
            reasons = case_result.violated_thresholds or [case_result.error or "assertion failed"]
            reason_str = "; ".join(str(r) for r in reasons)
            click.echo(f"::error file={suite_path},title={case_result.case_id}::{reason_str}")
        elif case_result.verdict == "no_baseline":
            click.echo(
                f"::warning file={suite_path},title={case_result.case_id}"
                f"::No baseline set — run `binex eval bless` to bless this case"
            )


# ---------------------------------------------------------------------------
# binex eval bless
# ---------------------------------------------------------------------------

@eval_group.command("calibrate")
@click.argument("calibration_file", type=click.Path(exists=False))
@click.option("--split", type=click.Choice(["dev", "test", "all"]), default="dev",
              show_default=True, help="Which labelled items to judge")
@click.option("--parallel", default=4, show_default=True, help="Concurrent judge calls")
@click.option("--yes", "assume_yes", is_flag=True, help="Skip the cost confirmation")
@click.option("--no-save", is_flag=True,
              help="Do not store the report (it includes the judged outputs)")
@click.option("--json", "json_out", is_flag=True, help="Output as JSON")
def eval_calibrate(
    calibration_file: str, split: str, parallel: int, assume_yes: bool, no_save: bool,
    json_out: bool,
) -> None:
    """Measure an LLM judge against human labels (TPR, TNR, agreement).

    CALIBRATION_FILE holds the judge, written as it is used (a node
    `judge:` block or a suite `type: llm_judge` assert), and items labelled
    pass/fail by a human in a dev or test split. Spends tokens: the cost is
    estimated and confirmed first. The report is stored with the judged outputs
    in the local database and shown in the web UI (Eval, Calibration).
    """
    from binex.eval.calibration import (
        compute_metrics,
        estimate,
        file_hash,
        judged_items,
        load_calibration_set,
        run_calibration,
        stored_report,
    )

    try:
        digest = file_hash(Path(calibration_file))
        cal = load_calibration_set(Path(calibration_file))
    except FileNotFoundError:
        click.echo(f"Error: Calibration file not found: {calibration_file}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)
    items = cal.select(split)
    if not items:
        click.echo(f"Error: no items in split '{split}'", err=True)
        sys.exit(2)

    est = estimate(cal, items)
    cost = f"~${est['cost']:.4f}" if est["cost"] is not None else "unknown (unpriced model)"
    # Always shown (on stderr): Binex spending tokens is never silent.
    click.echo(
        f"Calibration: {est['calls']} judge call(s) on '{est['model']}'"
        f"{' (reasoning model)' if est['reasoning'] else ''}, "
        f"~{est['total_tokens']} tokens, estimated cost {cost}.",
        err=True,
    )
    if est["rpm"] is not None:
        minutes = (est["calls"] - 1) / est["rpm"]
        click.echo(
            f"Rate limit: {est['rpm']:g} requests/min, so at least {minutes:.1f} min.", err=True,
        )
    if not assume_yes and not click.confirm("Proceed?", default=False, err=True):
        click.echo("Skipped calibration.", err=True)
        return

    verdicts, spend = asyncio.run(run_calibration(cal, items, parallel=parallel))
    retried = f", {spend['retries']} retried request(s)" if spend["retries"] else ""
    actual = f"${spend['cost']:.6f}" if spend["cost"] is not None else "unknown (unpriced model)"
    click.echo(
        f"Judge spend: {spend['calls']} calls, "
        f"{spend['prompt_tokens'] + spend['completion_tokens']} tokens, actual cost {actual}"
        f"{retried}",
        err=True,
    )
    report = {
        "name": cal.name, "judge_kind": cal.kind, "model": cal.model, "split": split,
        **compute_metrics(verdicts), "spend": spend,
    }
    if not no_save:
        asyncio.run(_save_calibration(
            stored_report(cal, report, path=Path(calibration_file), digest=digest),
            judged_items(items, verdicts),
        ))
    if json_out:
        click.echo(json.dumps(report, indent=2))
        return
    _print_calibration(report)


async def _save_calibration(report: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Store the report. The judge is already paid, so a failure only warns."""
    exec_store, _ = _get_stores()
    try:
        report_id = await exec_store.save_calibration_report(report, items)
    except Exception as exc:  # noqa: BLE001 — the report must still be printed
        click.echo(f"Warning: the report was not saved: {exc}", err=True)
    else:
        click.echo(f"Saved report {report_id} with the judged outputs.", err=True)
    finally:
        await exec_store.close()


def _print_calibration(r: dict[str, Any]) -> None:
    def rate(value: float | None, ci: list[float] | None, n: int) -> str:
        if value is None or ci is None:
            return "n/a (no items with this label were decided)"
        return f"{value:.0%} (95% CI {_pct_range(ci)}, n={n})"

    c = r["confusion"]
    click.echo(f"Judge calibration: {r['name']} ({r['judge_kind']}, {r['model']}), "
               f"split: {r['split']}")
    if r["split"] in ("test", "all"):
        click.echo("  Test split: do not tune the judge prompt on these results — "
                   "that turns the test set into a dev set.")
    click.echo()
    click.echo("                 judge pass   judge fail")
    click.echo(f"  human pass     {c['tp']:>10}   {c['fn']:>10}")
    click.echo(f"  human fail     {c['fp']:>10}   {c['tn']:>10}")
    click.echo()
    click.echo(f"  TPR (judge passes what humans pass): "
               f"{rate(r['tpr'], r['tpr_ci'], c['tp'] + c['fn'])}")
    click.echo(f"  TNR (judge fails what humans fail): "
               f"{rate(r['tnr'], r['tnr_ci'], c['tn'] + c['fp'])}")
    click.echo(f"  Agreement: {rate(r['agreement'], r['agreement_ci'], r['decided'])}")
    unknown = r["unknown"]["pass"] + r["unknown"]["fail"]
    error = r["error"]["pass"] + r["error"]["fail"]
    click.echo(f"  Coverage: {r['decided']}/{r['total']} decided "
               f"({unknown} unknown, {error} error — not in the rates above)")
    if r["disagreements"]:
        click.echo("\nDisagreements:")
        for d in r["disagreements"]:
            click.echo(f"  {d['id']}: human {d['label']}, judge {d['judge']} — {d['reason']}")
    if r["undecided"]:
        click.echo("\nNot decided:")
        for d in r["undecided"]:
            click.echo(f"  {d['id']}: human {d['label']}, judge {d['judge']} — {d['reason']}")


@eval_group.command("history")
@click.argument("suite", type=click.Path(exists=False))
@click.option("--limit", default=20, show_default=True, help="Executions to list")
@click.option("--json", "json_out", is_flag=True, help="Output as JSON")
def eval_history(suite: str, limit: int, json_out: bool) -> None:
    """List recent executions of SUITE, newest first, with their ids."""
    eval_suite = _load_suite_or_exit(suite)
    rows = asyncio.run(_history_async(eval_suite.name, limit))
    if json_out:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        click.echo(f"No executions of suite '{eval_suite.name}' recorded.")
        return
    for r in rows:
        if not r["readable"]:
            click.echo(f"{r['id']}  {r['executed_at']}  unreadable (stored result is damaged)")
            continue
        trials = f"  trials={r['trials']}" if r["trials"] > 1 else ""
        click.echo(f"{r['id']}  {r['executed_at']}  pass {r['passed']}/{r['total']}{trials}")


async def _history_async(suite_name: str, limit: int) -> list[dict[str, Any]]:
    exec_store, _ = _get_stores()
    try:
        records = await exec_store.list_eval_results(limit=limit, suite_name=suite_name)
    finally:
        await exec_store.close()
    rows = []
    for rec in records:
        row = {"id": rec["id"], "executed_at": rec["executed_at"]}
        if rec["payload"] is None:
            rows.append({**row, "readable": False, "passed": None, "total": None, "trials": None})
            continue
        cases = rec["payload"].get("cases", [])
        rows.append({
            **row,
            "readable": True,
            "passed": sum(c.get("verdict") != "fail" for c in cases),
            "total": len(cases),
            "trials": rec["payload"].get("trials", 1),
        })
    return rows


@eval_group.command("compare")
@click.argument("result_a")
@click.argument("result_b")
@click.option("--suite", "suite", type=click.Path(exists=False), default=None,
              help="Suite file; needed to resolve 'latest' / 'previous'")
@click.option("--json", "json_out", is_flag=True, help="Output as JSON")
def eval_compare(result_a: str, result_b: str, suite: str | None, json_out: bool) -> None:
    """Paired comparison of two executions of one suite (exact McNemar test).

    RESULT_A and RESULT_B are execution ids from `binex eval history`, or
    'latest' / 'previous' together with --suite. Cases are paired by id; a case
    passes unless its verdict is fail.
    """
    from binex.eval.stats import compare_results

    aliases = {"latest", "previous"}
    suite_name = None
    if {result_a, result_b} & aliases:
        if suite is None:
            click.echo("Error: 'latest' / 'previous' need --suite <suite.yaml>", err=True)
            sys.exit(2)
        suite_name = _load_suite_or_exit(suite).name
    try:
        a, b = asyncio.run(_load_pair(result_a, result_b, suite_name))
        comparison = compare_results(a, b)
    except LookupError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)
    if json_out:
        click.echo(json.dumps(comparison, indent=2, default=str))
        return
    _print_comparison(comparison)


async def _load_pair(
    ref_a: str, ref_b: str, suite_name: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    exec_store, _ = _get_stores()
    try:
        recent = (
            await exec_store.list_eval_results(limit=2, suite_name=suite_name)
            if suite_name else []
        )

        async def resolve(ref: str) -> dict[str, Any]:
            if ref in ("latest", "previous"):
                index = 0 if ref == "latest" else 1
                if len(recent) <= index:
                    raise LookupError(
                        f"suite '{suite_name}' has no '{ref}' execution recorded"
                    )
                record = recent[index]
            else:
                found = await exec_store.get_eval_result(ref)
                if found is None:
                    raise LookupError(f"eval execution '{ref}' not found")
                record = found
            if record["payload"] is None:
                raise LookupError(
                    f"eval execution '{record['id']}' cannot be read: "
                    "its stored result is damaged"
                )
            return {**record["payload"], "id": record["id"],
                    "executed_at": record["executed_at"]}

        return await resolve(ref_a), await resolve(ref_b)
    finally:
        await exec_store.close()


def _print_comparison(cmp: dict[str, Any]) -> None:
    for label in ("a", "b"):
        side = cmp[label]
        ci = side["pass_rate_ci"]
        rate = (
            f"{side['passed'] / side['total']:.0%}, CI {_pct_range(ci)}"
            if ci else "no cases"
        )
        click.echo(
            f"{label.upper()}: {side['id']} ({side['executed_at']})  "
            f"pass {side['passed']}/{side['total']} ({rate})"
        )
    click.echo()
    click.echo(
        f"Paired on {cmp['paired']} cases: both pass {cmp['both_pass']}, "
        f"both fail {cmp['both_fail']}"
    )
    for key, arrow in (("pass_to_fail", "pass → fail"), ("fail_to_pass", "fail → pass")):
        cases = cmp[key]
        listed = f"  ({', '.join(cases)})" if cases else ""
        click.echo(f"  {arrow}: {len(cases)}{listed}")
    for key, label in (("only_in_a", "A"), ("only_in_b", "B")):
        if cmp[key]:
            click.echo(f"  only in {label} (not paired): {', '.join(cmp[key])}")
    verdict = "significant" if cmp["significant"] else "not significant"
    click.echo(f"McNemar exact p = {cmp['p_value']:.3g} — {verdict} at {cmp['alpha']}")


def _load_suite_or_exit(suite: str) -> Any:
    try:
        return load_suite(Path(suite))
    except FileNotFoundError:
        click.echo(f"Error: Suite file not found: {suite}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)


@eval_group.command("bless")
@click.argument("suite", type=click.Path(exists=False))
@click.option("--case", "case_id", default=None, help="Bless only this case id")
@click.option("--run", "run_id", default=None, help="Bless a specific run id")
@click.option("--force", is_flag=True, help="Allow blessing a run not tagged to this suite+case")
def eval_bless(suite: str, case_id: str | None, run_id: str | None, force: bool) -> None:
    """Bless runs as baselines for SUITE.

    Without --run, each case gets the last passing trial of the latest suite
    execution that ran it; a case whose latest execution had no passing trial
    is skipped rather than blessed as a failure.
    """
    suite_path = Path(suite)
    try:
        eval_suite = load_suite(suite_path)
    except FileNotFoundError:
        click.echo(f"Error: Suite file not found: {suite}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    exec_store, art_store = _get_stores()
    try:
        asyncio.run(_bless_async(eval_suite, case_id, run_id, force, exec_store))
    finally:
        asyncio.run(exec_store.close())


async def latest_passing_trial(
    exec_store: Any, suite_name: str, case_id: str,
) -> str | None:
    """Run to bless for a case, from the latest suite execution that ran it.

    Returns the run id of that execution's last passing trial (#151), ``""``
    when it had no passing trial, or ``None`` when no stored result covers the
    case. Results saved before #151 have no ``trials`` and count as one trial:
    the case run, passing when its verdict was not ``fail``.
    """
    for record in await exec_store.list_eval_results(limit=50, suite_name=suite_name):
        if record["payload"] is None:
            click.echo(
                f"Warning: skipping eval execution '{record['id']}': "
                "its stored result is damaged",
                err=True,
            )
            continue
        case = next(
            (c for c in record["payload"].get("cases", []) if c.get("case_id") == case_id),
            None,
        )
        if case is None:
            continue
        trials = case.get("trials") or [{
            "run_id": case.get("run_id"),
            "outcome": "fail" if case.get("verdict") == "fail" else "pass",
        }]
        passing = [t["run_id"] for t in trials if t.get("outcome") == "pass" and t.get("run_id")]
        return passing[-1] if passing else ""
    return None


async def _bless_async(
    eval_suite: Any,
    case_id: str | None,
    run_id: str | None,
    force: bool,
    exec_store: Any,
) -> None:
    # Get runs tagged to this suite
    all_runs = await exec_store.list_runs(limit=500)
    suite_runs = [
        r for r in all_runs
        if r.eval_suite_id == eval_suite.name
    ]

    target_cases = [c for c in eval_suite.cases if case_id is None or c.id == case_id]

    for case in target_cases:
        case_runs = [r for r in suite_runs if r.eval_case_id == case.id]

        if run_id:
            # Find the specific run
            match = next((r for r in case_runs if r.run_id == run_id), None)
            if match is None and not force:
                click.echo(
                    f"Error: Run '{run_id}' is not tagged with suite='{eval_suite.name}' "
                    f"case='{case.id}'. Use --force to override.",
                    err=True,
                )
                sys.exit(2)
            chosen_run_id = run_id
        else:
            if not case_runs:
                click.echo(f"  {case.id}: no tagged runs found, skipping")
                continue
            latest = await latest_passing_trial(exec_store, eval_suite.name, case.id)
            if latest == "":
                click.echo(
                    f"  {case.id}: no passing run in the latest execution, skipping "
                    "(use --run to bless a specific run)"
                )
                continue
            # No eval result recorded for this case: the latest run, as before.
            chosen_run_id = latest or case_runs[-1].run_id

        await exec_store.set_baseline(eval_suite.name, case.id, chosen_run_id)
        click.echo(f"  Blessed {case.id} → {chosen_run_id}")


# ---------------------------------------------------------------------------
# binex eval baselines
# ---------------------------------------------------------------------------

@eval_group.command("baselines")
@click.argument("suite", type=click.Path(exists=False))
@click.option("--json", "json_out", is_flag=True, help="Output as JSON")
def eval_baselines(suite: str, json_out: bool) -> None:
    """List current baselines for all cases in SUITE."""
    suite_path = Path(suite)
    try:
        eval_suite = load_suite(suite_path)
    except FileNotFoundError:
        click.echo(f"Error: Suite file not found: {suite}", err=True)
        sys.exit(2)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    exec_store, art_store = _get_stores()
    try:
        asyncio.run(_baselines_async(eval_suite, json_out, exec_store))
    finally:
        asyncio.run(exec_store.close())


async def _baselines_async(eval_suite: Any, json_out: bool, exec_store: Any) -> None:
    import json as json_mod

    baselines = await exec_store.get_baselines(eval_suite.name)

    rows = []
    for case in eval_suite.cases:
        run_id = baselines.get(case.id)
        rows.append({
            "case_id": case.id,
            "run_id": run_id,
            "missing": run_id is None,
        })

    if json_out:
        click.echo(json_mod.dumps({"suite": eval_suite.name, "baselines": rows}, indent=2))
        return

    click.echo(f"Baselines for suite: {eval_suite.name}")
    for row in rows:
        status = "MISSING" if row["missing"] else row["run_id"]
        click.echo(f"  {row['case_id']}: {status}")


# ---------------------------------------------------------------------------
# binex eval golden  (issue #60 — formerly top-level `binex eval`)
# ---------------------------------------------------------------------------



async def _resolve_baseline_ref(ref: str) -> str:
    """Resolve a --baseline value, which may name a blessed suite baseline."""
    from binex.eval.baselines import resolve_baseline

    exec_store, _ = _get_stores()
    try:
        return await resolve_baseline(ref, exec_store)
    finally:
        await exec_store.close()


@eval_group.command("golden", epilog="""\b
Examples:
  binex eval golden workflow.yaml                        Run + enforce node assertions
  binex eval golden workflow.yaml --baseline run_abc123  Compare against a golden run
  binex eval golden workflow.yaml --baseline run_abc123 \\
      --min-similarity 0.9 --max-cost-delta 0.01         Loosen regression thresholds
""")
@click.argument("workflow_file", type=click.Path(exists=True))
@click.option("--var", multiple=True, help="Variable substitution key=value")
@click.option("--baseline", default=None,
              help="Golden run to diff against: a run ID, or SUITE:CASE naming "
                   "a baseline blessed with `binex eval bless`")
@click.option("--min-similarity", type=float, default=1.0, show_default=True,
              help="Content similarity floor vs baseline (1.0 = must be identical)")
@click.option("--max-latency-delta-ms", type=float, default=None,
              help="Fail if total latency grows by more than this (ms)")
@click.option("--max-cost-delta", type=float, default=None,
              help="Fail if total cost grows by more than this")
@click.option("--gateway", "gateway_url", default=None,
              help="A2A Gateway URL for routing a2a:// agents")
@click.option("--json", "--json-output", "json_out", is_flag=True,
              help="Output as JSON")
def eval_golden(
    workflow_file: str,
    var: tuple[str, ...],
    baseline: str | None,
    min_similarity: float,
    max_latency_delta_ms: float | None,
    max_cost_delta: float | None,
    gateway_url: str | None,
    json_out: bool,
) -> None:
    """Run a workflow and gate on assertions and/or a baseline diff."""
    import json

    from binex.cli.run import _parse_vars
    from binex.eval.baselines import BaselineNotFoundError
    from binex.eval.golden import EvalError, EvalThresholds, run_eval

    user_vars = _parse_vars(var)
    thresholds = EvalThresholds(
        min_similarity=min_similarity,
        max_latency_delta_ms=max_latency_delta_ms,
        max_cost_delta=max_cost_delta,
    )

    if baseline is not None:
        # A blessed suite baseline and a golden run are the same thing; accept
        # either way of naming one.
        try:
            baseline = asyncio.run(_resolve_baseline_ref(baseline))
        except BaselineNotFoundError as exc:
            click.echo(f"Error: {exc}", err=True)
            sys.exit(2)

    try:
        report = asyncio.run(run_eval(
            workflow_file,
            user_vars=user_vars,
            baseline=baseline,
            thresholds=thresholds,
            gateway_url=gateway_url,
        ))
    except EvalError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    if json_out:
        click.echo(json.dumps({
            "run_id": report.run_id,
            "run_status": report.run_status,
            "baseline_run_id": report.baseline_run_id,
            "node_errors": [
                {"node": nid, "error": err} for nid, err in report.node_errors
            ],
            "divergences": report.divergences,
            "passed": report.passed,
        }, indent=2))
    else:
        _print_golden_report(report)

    sys.exit(0 if report.passed else 1)


def _print_golden_report(report: object) -> None:
    """Render a human-readable eval report to stderr/stdout."""
    r = report  # typed loosely to avoid importing the dataclass here
    click.echo(f"Run: {r.run_id}  ({r.run_status})")  # type: ignore[attr-defined]

    for node_id, err in r.node_errors:  # type: ignore[attr-defined]
        click.echo(f"  [{node_id}] {err}", err=True)

    if r.baseline_run_id:  # type: ignore[attr-defined]
        click.echo(f"Baseline: {r.baseline_run_id}")  # type: ignore[attr-defined]
        if r.divergences:  # type: ignore[attr-defined]
            click.echo("Divergences:", err=True)
            for d in r.divergences:  # type: ignore[attr-defined]
                click.echo(f"  - {d}", err=True)
        else:
            click.echo("No divergence beyond thresholds.")

    if r.passed:  # type: ignore[attr-defined]
        click.echo("PASS")
    else:
        click.echo("FAIL", err=True)
