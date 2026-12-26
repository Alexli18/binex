"""Rich-formatted debug report output (optional dependency)."""

from __future__ import annotations

from rich.console import Group
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from binex.cli.ui import STATUS_CONFIG, get_console, make_panel
from binex.trace.debug_report import DebugReport, NodeReport, _truncate, assertion_lines


def format_debug_report_rich(
    report: DebugReport,
    *,
    node_filter: str | None = None,
    errors_only: bool = False,
) -> None:
    """Print a debug report with rich colors directly to the terminal."""
    from binex.trace.debug_report import _filter_nodes

    console = get_console()

    # Header
    _, status_style = STATUS_CONFIG.get(report.status, (report.status, "dim"))
    header = Text()
    header.append(f"Debug: {report.run_id}\n", style="bold")
    header.append(f"Workflow: {report.workflow_name}\n")
    header.append("Status:   ")
    header.append(report.status, style=f"bold {status_style}")
    header.append(f" ({report.completed_nodes}/{report.total_nodes} completed)\n")
    header.append(f"Duration: {report.duration_ms / 1000}s")

    console.print(make_panel(header, title="Debug Report"))

    nodes = _filter_nodes(report.nodes, node_filter, errors_only)
    for node in nodes:
        console.print(_render_node_rich(node))


# "unknown" and "error" are not rejections, so they do not look like one
_ASSERTION_STYLE = {
    "passed": "green", "failed": "red", "unknown": "yellow", "error": "magenta",
}


def _render_node_rich(node: NodeReport) -> Panel:
    """Render a single node as a rich Panel."""
    _, style = STATUS_CONFIG.get(node.status, (node.status, "dim"))
    # Extract base color from style (e.g. "red bold" -> "red", "dim" -> "dim")
    color = style.split()[0]
    title = escape(f"{node.node_id} [{node.status}]")
    if node.latency_ms:
        title += f" {node.latency_ms}ms"

    if node.status == "skipped":
        parts = _render_skipped_node_parts(node)
    else:
        parts = _render_active_node_parts(node)

    return Panel(Group(*parts), title=title, border_style=color)


def _render_skipped_node_parts(node: NodeReport) -> list[Text | Markdown]:
    """Build renderable parts for a skipped node."""
    meta = Text()
    if node.blocked_by:
        meta.append(f"  Blocked by: {', '.join(node.blocked_by)}", style="dim")
    return [meta]


def _render_active_node_parts(node: NodeReport) -> list[Text | Markdown]:
    """Build renderable parts for an active (non-skipped) node."""
    parts: list[Text | Markdown] = []
    meta = Text()
    meta.append(f"  Agent:  {node.agent_id}\n")
    if node.prompt:
        meta.append(f"  Prompt: {_truncate(node.prompt)}\n")
    for art in node.input_artifacts:
        meta.append(f"  Input:  {art.id} <- {art.lineage.produced_by}\n")
    for art in node.output_artifacts:
        meta.append(f"  Output: {art.id} ({art.type})\n")
    for status, text in assertion_lines(node):
        for line in text.split("\n"):
            meta.append(f"  {line}\n", style=_ASSERTION_STYLE.get(status, ""))
    if node.error:
        meta.append(f"  ERROR:  {node.error}", style="bold red")
    parts.append(meta)

    for art in node.output_artifacts:
        content_str = art.content if art.content is not None else ""
        if not isinstance(content_str, str):
            import json
            content_str = json.dumps(content_str, default=str, indent=2)
        if content_str:
            parts.append(Markdown(content_str))

    return parts


__all__ = ["format_debug_report_rich"]
