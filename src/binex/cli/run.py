"""CLI `binex run` and `binex cancel` commands."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import click
import yaml

from binex.cli import get_stores, render_terminal_artifacts
from binex.cli.adapter_registry import register_workflow_adapters
from binex.cli.run_id import RUN_ID
from binex.cli.run_progress import can_use_live, install_live_wrapper, install_verbose_wrapper
from binex.models.artifact import Artifact
from binex.runtime.orchestrator import Orchestrator
from binex.workflow_spec.loader import load_workflow
from binex.workflow_spec.validator import check_implicit_deadline, validate_workflow

VERBOSE_CONTENT_MAX_LEN = 2000


def _get_stores() -> Any:
    """Create default stores. Extracted for test patching."""
    return get_stores()


@click.command("run", epilog="""\b
Examples:
  binex run workflow.yaml                       Run a workflow
  binex run workflow.yaml --var topic="AI"      Pass variables
  binex run workflow.yaml -v                    Verbose per-node output
  binex run workflow.yaml --json                Machine-readable output
""")
@click.argument("workflow_file", type=click.Path(exists=True))
@click.option("--var", multiple=True, help="Variable substitution key=value")
@click.option("--json-output", "--json", "json_out", is_flag=True, help="Output as JSON")
@click.option("--verbose", "-v", is_flag=True, help="Show artifact contents after each step")
@click.option("--stream/--no-stream", "stream_out", default=None,
              help="Stream LLM output tokens (auto-enabled in TTY, use --no-stream to disable)")
@click.option("--gateway", "gateway_url", default=None,
              help="A2A Gateway URL for routing a2a:// agents (e.g. http://localhost:8421)")
@click.option("--cache", is_flag=True,
              help="Reuse cached results for unchanged nodes (iteration mode)")
@click.option("--offline", is_flag=True,
              help="Run only from cache; a cache miss fails the node (implies --cache)")
@click.option("--no-fallback", "no_fallback", is_flag=True,
              help="Disable model fallback chains (for clean model benchmarks)")
@click.option("--frozen", is_flag=True,
              help="Fail if the workflow has drifted from its lockfile")
@click.option("--lockfile", default="binex.lock", show_default=True,
              help="Lockfile path used with --frozen")
def run_cmd(
    workflow_file: str, var: tuple[str, ...], json_out: bool, verbose: bool,
    stream_out: bool | None, gateway_url: str | None,
    cache: bool, offline: bool, no_fallback: bool,
    frozen: bool, lockfile: str,
) -> None:
    """Execute a workflow definition."""
    if no_fallback:
        import os
        os.environ["BINEX_NO_FALLBACK"] = "1"
    user_vars = _parse_vars(var)
    try:
        spec = load_workflow(workflow_file, user_vars=user_vars)
    except ValueError as exc:  # broken YAML, an invalid or unsupported field
        click.echo(f"Error: {exc}", err=True)
        sys.exit(2)

    if frozen:
        _check_frozen(spec, lockfile)

    _warn_var_mismatches(workflow_file, user_vars)

    errors = validate_workflow(spec)
    if errors:
        for err in errors:
            click.echo(f"Error: {err}", err=True)
        click.echo(
            f"\nTip: run 'binex validate {workflow_file}' for details, "
            "or 'binex scaffold workflow --list-patterns' for valid examples.",
            err=True,
        )
        sys.exit(2)
    for warning in check_implicit_deadline(spec):
        click.echo(f"Warning: {warning}", err=True)

    summary, node_errors, artifacts = asyncio.run(
        _run(
            spec, verbose, stream_out=stream_out, gateway_url=gateway_url,
            cache=cache or offline, offline=offline,
        ),
    )

    # Identify terminal nodes (no downstream dependents)
    all_deps = {dep for node in spec.nodes.values() for dep in node.depends_on}
    terminal_nodes = [nid for nid in spec.nodes if nid not in all_deps]

    if json_out:
        _print_json_output(summary, spec, artifacts, terminal_nodes, verbose)
    else:
        for node_id, err in node_errors:
            click.echo(f"  [{node_id}] Error: {err}", err=True)
        _print_text_output(summary, spec, artifacts, terminal_nodes)

    sys.exit(0 if summary.status == "completed" else 1)


def _print_json_output(
    summary: Any, spec: Any, artifacts: Any,
    terminal_nodes: list[str], verbose: bool,
) -> None:
    """Format and print JSON run output."""
    data = summary.model_dump()
    if verbose:
        data["artifacts"] = [
            {"node": a.lineage.produced_by, "type": a.type, "content": a.content}
            for a in artifacts
        ]
    data["output"] = {
        a.lineage.produced_by: a.content
        for a in artifacts
        if a.lineage.produced_by in terminal_nodes
    }
    if spec.budget:
        data["budget"] = spec.budget.max_cost
        data["remaining_budget"] = spec.budget.max_cost - summary.total_cost
    click.echo(json.dumps(data, default=str, indent=2))


def _print_text_output(summary: Any, spec: Any, artifacts: Any, terminal_nodes: list[str]) -> None:
    """Format and print human-readable run output."""
    from binex.cli import has_rich

    if has_rich():
        _print_rich_output(summary, spec, artifacts, terminal_nodes)
        return

    # Plain-text fallback (also used by CliRunner in tests)
    click.echo(f"Run ID: {summary.run_id}")
    click.echo(f"Workflow: {summary.workflow_name}")
    click.echo(f"Status: {summary.status}")
    click.echo(f"Nodes: {summary.completed_nodes}/{summary.total_nodes} completed")
    if summary.failed_nodes:
        click.echo(f"Failed: {summary.failed_nodes}")

    if summary.total_cost > 0:
        click.echo(f"Cost: ${summary.total_cost:.2f}")
    if spec.budget:
        remaining = spec.budget.max_cost - summary.total_cost
        click.echo(f"Budget: ${spec.budget.max_cost:.2f} (remaining: ${remaining:.2f})")
    if summary.status == "over_budget" and spec.budget:
        click.echo("Budget exceeded \u2014 run stopped")
        click.echo(
            f"Spent: ${summary.total_cost:.2f} / Budget: ${spec.budget.max_cost:.2f}"
        )

    if summary.status == "completed" and artifacts:
        render_terminal_artifacts(artifacts, terminal_nodes)

    if summary.status != "completed":
        click.echo(
            f"\nTip: run 'binex debug {summary.run_id}' for full details",
            err=True,
        )


def _print_rich_output(summary: Any, spec: Any, artifacts: Any, terminal_nodes: list[str]) -> None:
    """Print styled run output using rich panels."""
    from rich.console import Group
    from rich.text import Text

    from binex.cli.ui import get_console, make_header, make_panel, status_text

    header = make_header(
        workflow=summary.workflow_name,
        run_id=summary.run_id,
    )

    status_line = Text()
    status_line.append("Status: ", style="dim")
    status_line.append_text(status_text(summary.status))
    status_line.append(
        f"  ({summary.completed_nodes}/{summary.total_nodes} nodes)", style="dim",
    )

    parts: list[Text] = [header, Text(), status_line]

    if summary.total_cost > 0:
        cost_line = Text()
        cost_line.append("Cost: ", style="dim")
        cost_line.append(f"${summary.total_cost:.4f}", style="bold")
        parts.append(cost_line)

    if spec.budget:
        remaining = spec.budget.max_cost - summary.total_cost
        budget_line = Text()
        budget_line.append("Budget: ", style="dim")
        budget_line.append(f"${spec.budget.max_cost:.2f}", style="bold")
        budget_line.append(f" (remaining: ${remaining:.2f})", style="dim")
        parts.append(budget_line)

    if summary.status == "over_budget":
        parts.append(Text("Budget exceeded \u2014 run stopped", style="red bold"))

    get_console().print(make_panel(Group(*parts), title="Run Complete"))

    if summary.status == "completed" and artifacts:
        render_terminal_artifacts(artifacts, terminal_nodes)

    if summary.status != "completed":
        click.echo(
            f"\nTip: run 'binex debug {summary.run_id}' for full details",
            err=True,
        )


async def _run(
    spec: Any, verbose: bool = False, *,
    stream_out: bool | None = None, gateway_url: str | None = None,
    cache: bool = False, offline: bool = False,
) -> tuple[Any, list[tuple[str, str]], list[Artifact]]:
    execution_store, artifact_store = _get_stores()

    # Determine streaming: explicit flag, or auto-detect from TTY
    is_tty = sys.stdout.isatty()
    use_stream = stream_out if stream_out is not None else is_tty

    stream_callback = None
    if use_stream:
        def stream_callback(token: str) -> None:
            click.echo(token, nl=False)

    orch = Orchestrator(
        artifact_store=artifact_store,
        execution_store=execution_store,
        stream=use_stream,
        stream_callback=stream_callback,
        cache=cache,
        offline=offline,
    )

    all_artifacts: list[Artifact] = []

    # Determine output mode: live table (TTY + rich), plain verbose, or quiet
    use_live = verbose and can_use_live()

    if use_live:
        return await _run_with_live(
            orch, spec, execution_store, artifact_store, all_artifacts,
        )

    if verbose:
        install_verbose_wrapper(
            orch,
            on_node_done=lambda nid, na: _verbose_collect_artifacts(nid, na, all_artifacts),
        )

    from binex.plugins import PluginRegistry

    plugin_registry = PluginRegistry()
    plugin_registry.discover()

    register_workflow_adapters(
        orch.dispatcher, spec, gateway_url=gateway_url,
        plugin_registry=plugin_registry,
    )

    try:
        summary = await orch.run_workflow(spec)

        errors = _collect_errors(await execution_store.list_records(summary.run_id))

        if verbose:
            _show_skipped_nodes(spec, summary, await execution_store.list_records(summary.run_id))
        else:
            all_artifacts = await artifact_store.list_by_run(summary.run_id)

        return summary, errors, all_artifacts
    finally:
        await execution_store.close()


async def _run_with_live(
    orch: Any, spec: Any, execution_store: Any,
    artifact_store: Any, all_artifacts: list[Artifact],
) -> tuple[Any, list[tuple[str, str]], list[Artifact]]:
    """Run workflow with a live-updating rich table."""
    from rich.live import Live

    from binex.cli.ui import LiveRunTable, get_console

    nodes_info: list[dict[str, Any]] = [
        {"id": nid, "agent": node.agent, "depends_on": list(node.depends_on)}
        for nid, node in spec.nodes.items()
    ]
    live_table = LiveRunTable(nodes_info)

    from binex.plugins import PluginRegistry

    plugin_registry = PluginRegistry()
    plugin_registry.discover()

    register_workflow_adapters(orch.dispatcher, spec, plugin_registry=plugin_registry)

    def _collect(node_id: str, node_artifacts_: dict[str, Any]) -> None:
        if node_id in node_artifacts_:
            for art in node_artifacts_[node_id]:
                all_artifacts.append(art)

    try:
        with Live(
            live_table.build(),
            console=get_console(stderr=True),
            refresh_per_second=4,
        ) as live:
            install_live_wrapper(orch, live_table, live, on_node_done=_collect)
            summary = await orch.run_workflow(spec)

        errors = _collect_errors(
            await execution_store.list_records(summary.run_id),
        )
        _show_skipped_nodes(
            spec, summary,
            await execution_store.list_records(summary.run_id),
        )
        return summary, errors, all_artifacts
    finally:
        await execution_store.close()


def _verbose_collect_artifacts(
    node_id: str, node_artifacts: dict[str, Any], all_artifacts: list[Artifact],
) -> None:
    """Collect artifacts from a node and print truncated content."""
    if node_id not in node_artifacts:
        return
    for art in node_artifacts[node_id]:
        all_artifacts.append(art)
        content = art.content
        if isinstance(content, str) and len(content) > VERBOSE_CONTENT_MAX_LEN:
            content = content[:VERBOSE_CONTENT_MAX_LEN] + "..."
        click.echo(f"  [{node_id}] -> {art.type}:", err=True)
        click.echo(f"{content}\n", err=True)


def _collect_errors(records: Any) -> list[tuple[str, str]]:
    """Extract (task_id, error) pairs from execution records."""
    return [(rec.task_id, rec.error) for rec in records if rec.error]


def _show_skipped_nodes(spec: Any, summary: Any, records: Any) -> None:
    """Print skipped node names in verbose mode."""
    skipped = summary.total_nodes - summary.completed_nodes - summary.failed_nodes
    if skipped > 0:
        executed_ids = {rec.task_id for rec in records}
        for node_id in spec.nodes:
            if node_id not in executed_ids:
                click.echo(f"  [skipped] {node_id}", err=True)


def _check_frozen(spec: Any, lockfile: str) -> None:
    """Fail the run if the workflow has drifted from its lockfile (issue #69)."""
    import json
    from pathlib import Path

    from binex.workflow_spec.freeze import check_drift

    lock_path = Path(lockfile)
    if not lock_path.exists():
        click.echo(
            f"Error: --frozen but lockfile '{lockfile}' not found. "
            f"Run 'binex freeze {spec.source_path or 'workflow.yaml'}' first.",
            err=True,
        )
        sys.exit(2)
    drift = check_drift(spec, json.loads(lock_path.read_text()))
    if drift:
        click.echo(f"Error: workflow has drifted from {lockfile}:", err=True)
        for d in drift:
            click.echo(f"  - {d}", err=True)
        sys.exit(2)


def _parse_vars(var_tuples: tuple[str, ...]) -> dict[str, str]:
    result = {}
    for v in var_tuples:
        if "=" not in v:
            raise click.BadParameter(f"Invalid var format: {v} (expected key=value)")
        key, value = v.split("=", 1)
        result[key] = value
    return result


def _warn_var_mismatches(workflow_file: str, user_vars: dict[str, str]) -> None:
    """Warn about --var keys that don't match workflow ${user.*} references.

    Reads the file: in the loaded workflow the given values are already in place.
    """
    from binex.runtime.user_vars import used_variables

    referenced = set(used_variables(yaml.safe_load(Path(workflow_file).read_text())))
    provided = set(user_vars)
    extra = provided - referenced
    missing = referenced - provided

    for key in sorted(extra):
        click.echo(f"Warning: --var '{key}' not referenced in workflow", err=True)
    for key in sorted(missing):
        click.echo(
            f"Warning: workflow references ${{user.{key}}} but no --var '{key}' provided",
            err=True,
        )


@click.command("cancel")
@click.argument("run_id", type=RUN_ID)
def cancel_cmd(run_id: str) -> None:
    """Cancel a running workflow by run ID.

    Note: this marks the run as cancelled in the database but cannot
    interrupt an in-progress execution.
    """
    result = asyncio.run(_cancel(run_id))
    if result == "not_found":
        click.echo(f"Error: Run '{run_id}' not found.", err=True)
        sys.exit(1)
    elif result == "not_running":
        click.echo(
            f"Error: Cannot cancel run '{run_id}' — not running.",
            err=True,
        )
        sys.exit(1)
    else:
        click.echo(f"Run '{run_id}' cancelled.")
        click.echo(
            "Note: this marks the run as cancelled in the database "
            "but cannot interrupt an in-progress execution.",
            err=True,
        )


async def _cancel(run_id: str) -> str:
    store, _ = _get_stores()
    try:
        run = await store.get_run(run_id)
        if run is None:
            return "not_found"
        if run.status != "running":
            return "not_running"
        run.status = "cancelled"
        await store.update_run(run)
        return "ok"
    finally:
        await store.close()
