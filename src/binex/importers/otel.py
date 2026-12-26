"""OTel → Binex converter.

Parses an OTLP/JSON ``ExportTraceServiceRequest`` and produces:
- One ``RunSummary`` per trace (``source="otel-import"``)
- One ``ExecutionRecord`` per span
- Optional ``Artifact``s (prompt/output) for AI-instrumented spans
- Optional ``CostRecord``s from token counts

Supported semantic conventions:
- OpenInference (``llm.*``) — LangChain / LlamaIndex / Arize
- OpenLLMetry / Traceloop and the OpenTelemetry conventions (``gen_ai.*``)

Messages are read as one JSON attribute or spread over many (``….0.content``).

No new runtime dependencies — uses ``json`` (stdlib) only.
litellm (prices) is imported lazily; an unknown price is recorded as such.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, CostSource
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore

_T = TypeVar("_T")

_STATUS_CODE_ERROR = (2, "STATUS_CODE_ERROR")  # exporters write either

# ---------------------------------------------------------------------------
# OTLP helpers
# ---------------------------------------------------------------------------

def _get_attr(attributes: list[dict[str, Any]], key: str) -> Any:
    """Extract a scalar value from OTLP attribute list by key."""
    for attr in attributes:
        if attr.get("key") == key:
            val = attr.get("value", {})
            if isinstance(val, dict):
                for vtype in ("stringValue", "intValue", "doubleValue", "boolValue"):
                    if vtype in val:
                        v = val[vtype]
                        # intValue may be a string in JSON encoding
                        if vtype == "intValue" and isinstance(v, str):
                            return int(v)
                        return v
            return val
    return None


def _ns_to_datetime(ns: Any) -> datetime:
    """Convert Unix nanoseconds (int or string) to UTC datetime."""
    ns_int = int(ns) if ns is not None else 0
    return datetime.fromtimestamp(ns_int / 1_000_000_000, tz=UTC)


def _ns_to_ms(start_ns: Any, end_ns: Any) -> int:
    """Return elapsed milliseconds between two nanosecond timestamps."""
    return max(0, int((int(end_ns) - int(start_ns)) / 1_000_000))


_SANITIZE_RE = re.compile(r"[^a-z0-9_\-]+")


def _sanitize_node_id(name: str, index: int = 0) -> str:
    """Convert a span name to a valid node-id string."""
    s = name.lower()
    s = _SANITIZE_RE.sub("_", s)
    s = s.strip("_")
    s = s[:64]
    if not s:
        s = f"span_{index}"
    return s


# ---------------------------------------------------------------------------
# Data container for a trace being processed
# ---------------------------------------------------------------------------

@dataclass
class _SpanInfo:
    raw: dict[str, Any]
    span_id: str
    parent_span_id: str | None
    task_id: str          # sanitized, deduplicated
    attrs: list[dict[str, Any]] = field(default_factory=list)
    scope_name: str = ""
    start_ns: int = 0
    end_ns: int = 0

    @property
    def failed(self) -> bool:
        return (self.raw.get("status") or {}).get("code") in _STATUS_CODE_ERROR


# ---------------------------------------------------------------------------
# OTel converter result
# ---------------------------------------------------------------------------

@dataclass
class OtelImportResult:
    """Result of converting a single OTLP trace."""

    run_summary: RunSummary
    records: list[ExecutionRecord]
    artifacts: list[Artifact]
    cost_records: list[CostRecord]
    warnings: list[str]


# ---------------------------------------------------------------------------
# Main converter
# ---------------------------------------------------------------------------

def _span_infos(resource_spans: list[dict[str, Any]]) -> dict[str, _SpanInfo]:
    """Every span by its id, each with a readable and unique task id."""
    raw_spans = [
        (span, ss.get("scope", {}).get("name", ""))
        for rs in resource_spans
        for ss in rs.get("scopeSpans", [])
        for span in ss.get("spans", [])
    ]
    infos: dict[str, _SpanInfo] = {}
    name_counts: dict[str, int] = {}  # sanitized name → occurrence count
    for idx, (raw, scope_name) in enumerate(raw_spans):
        base_id = _sanitize_node_id(raw.get("name", f"span_{idx}"), idx)
        count = name_counts[base_id] = name_counts.get(base_id, 0) + 1
        parent_span_id = raw.get("parentSpanId") or ""
        span_id = raw.get("spanId", f"span_{idx}")
        infos[span_id] = _SpanInfo(
            raw=raw,
            span_id=span_id,
            # An id of zeros means "no parent"
            parent_span_id=parent_span_id if parent_span_id.strip("0") else None,
            task_id=base_id if count == 1 else f"{base_id}-{count}",
            attrs=raw.get("attributes", []),
            scope_name=scope_name,
            start_ns=int(raw.get("startTimeUnixNano", 0)),
            end_ns=int(raw.get("endTimeUnixNano", 0)),
        )
    return infos


def _find_roots(infos: dict[str, _SpanInfo], warnings: list[str]) -> list[_SpanInfo]:
    """Root spans, oldest first. Spans with an unknown parent lose that parent."""
    roots = [i for i in infos.values() if i.parent_span_id is None]
    orphans = [
        i for i in infos.values()
        if i.parent_span_id is not None and i.parent_span_id not in infos
    ]
    if not roots:
        roots, orphans = orphans, []
        warnings.append(f"No root spans found — all {len(roots)} spans treated as roots.")
    roots.sort(key=lambda i: i.start_ns)

    if len(roots) > 1:
        warnings.append(f"Multiple root spans detected: {[i.task_id for i in roots]}")
    if orphans:
        warnings.append(f"Orphan spans attached as roots: {[i.task_id for i in orphans]}")
        for orphan in orphans:
            orphan.parent_span_id = None
    return roots


def _workflow_name(roots: list[_SpanInfo], resource_attrs: list[dict[str, Any]]) -> str:
    """Name of the first root span, or the service name if it has none."""
    name: str = roots[0].raw.get("name", "unknown") if roots else "unknown"
    if not name or name == "unknown":
        service = _get_attr(resource_attrs, "service.name")
        if service:
            return str(service)
    return name


def _first(cast: Callable[[Any], _T], *values: Any) -> _T | None:
    """The first value that is present, converted."""
    return next((cast(v) for v in values if v is not None), None)


# What OpenInference wraps every item of a list in
_WRAPPERS = ("message", "message_content", "tool_call")


def _flattened(attrs: list[dict[str, Any]], prefix: str) -> list[Any] | None:
    """The list that is spread over ``<prefix>.0.role``, ``<prefix>.0.content``, …

    Instrumentations write one attribute per value (#270).
    """
    tree: dict[str, Any] = {}
    for attr in attrs:
        key = attr.get("key") or ""
        if not key.startswith(prefix + "."):
            continue
        *path, last = key[len(prefix) + 1:].split(".")
        branch = tree
        for step in path:
            child = branch.setdefault(step, {})
            if not isinstance(child, dict):  # both `a` and `a.b`: keep the first
                break
            branch = child
        else:
            branch.setdefault(last, _get_attr([attr], key))
    items = _unwrap(tree)
    return items if isinstance(items, list) and items else None


def _unwrap(node: Any) -> Any:
    """Dicts with the keys 0, 1, … as lists, without the wrappers of their items."""
    if not isinstance(node, dict):
        return node
    if node and all(key.isdecimal() for key in node):
        return [_unwrap(node[key]) for key in sorted(node, key=int)]
    if len(node) == 1:
        [(key, value)] = node.items()
        if key in _WRAPPERS and isinstance(value, dict):
            return _unwrap(value)
    return {key: _unwrap(value) for key, value in node.items()}


def _with_instructions(attrs: list[dict[str, Any]], messages: Any) -> Any:
    """``gen_ai.input.messages`` after the system prompt, which has an attribute of
    its own when the client sent it apart from the messages."""
    if messages is None:
        return None
    system = _parse_json_or_str(_get_attr(attrs, "gen_ai.system_instructions"))
    parsed = _parse_json_or_str(messages)
    if not system or not isinstance(parsed, list):
        return messages
    return [{"role": "system", "parts": system}, *parsed]


@dataclass
class _LlmCall:
    """What the AI attributes of a span say; OpenInference wins over gen_ai."""

    input: Any
    output: Any
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost: float | None

    @classmethod
    def from_attrs(cls, attrs: list[dict[str, Any]]) -> _LlmCall | None:
        """None for a plain span."""
        if not any((a.get("key") or "").startswith(("llm.", "gen_ai.")) for a in attrs):
            return None

        def first(cast: Callable[[Any], _T], *keys: str) -> _T | None:
            return _first(cast, *(_get_attr(attrs, key) for key in keys))

        input_ = _first(
            _parse_json_or_str,
            _get_attr(attrs, "llm.input_messages"), _flattened(attrs, "llm.input_messages"),
            _with_instructions(attrs, _get_attr(attrs, "gen_ai.input.messages")),
            _get_attr(attrs, "gen_ai.prompt"), _flattened(attrs, "gen_ai.prompt"),
        )
        output = _first(
            _parse_json_or_str,
            _get_attr(attrs, "llm.output_messages"), _flattened(attrs, "llm.output_messages"),
            _get_attr(attrs, "gen_ai.output.messages"),
            _get_attr(attrs, "gen_ai.completion"), _flattened(attrs, "gen_ai.completion"),
        )
        return cls(
            input=input_,
            output=output,
            model=first(
                str, "llm.model_name", "gen_ai.request.model", "gen_ai.response.model",
            ),
            prompt_tokens=first(
                int, "llm.token_count.prompt",
                "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens",
            ),
            completion_tokens=first(
                int, "llm.token_count.completion",
                "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens",
            ),
            cost=first(
                float, "llm.cost.total", "llm.token_count.total_cost",
                "gen_ai.usage.total_cost",
            ),
        )


def _cost_record(call: _LlmCall, run_id: str, task_id: str) -> CostRecord | None:
    """Spend of *call*; None when the span says nothing about it."""
    if call.cost is None and call.prompt_tokens is None and call.model is None:
        return None
    cost = call.cost
    source: CostSource = "agent_report"
    if cost is None:
        source = "llm_tokens"
        if call.prompt_tokens is not None and call.model is not None:
            from binex.cost_simulation import price_tokens  # imports litellm

            cost = price_tokens(call.model, call.prompt_tokens, call.completion_tokens or 0)
        if cost is None:
            cost, source = 0.0, "llm_tokens_unavailable"
    return CostRecord(
        id=f"{run_id}-cost-{task_id}",
        run_id=run_id,
        task_id=task_id,
        model=call.model,
        cost=cost,
        source=source,
        prompt_tokens=call.prompt_tokens,
        completion_tokens=call.completion_tokens,
    )


def convert_trace(
    resource_spans: list[dict[str, Any]],
    *,
    source: str = "otel-import",
) -> OtelImportResult:
    """Convert a list of ``resourceSpans`` into Binex domain objects.

    Args:
        resource_spans: The ``resourceSpans`` array from an OTLP JSON export.
        source: The source tag to attach to the ``RunSummary``.

    Returns:
        An ``OtelImportResult`` containing all produced domain objects plus
        any non-fatal warning messages.
    """
    warnings: list[str] = []
    infos = _span_infos(resource_spans)
    if not infos:
        warnings.append("No spans found in trace — skipped.")
        placeholder = RunSummary(
            run_id="otel-" + uuid.uuid4().hex[:12],
            workflow_name="unknown",
            status="completed",
            total_nodes=0,
            source=source,
        )
        return OtelImportResult(placeholder, [], [], [], warnings)

    first_resource, first_span = next(
        (rs, span)
        for rs in resource_spans for ss in rs.get("scopeSpans", []) for span in ss.get("spans", [])
    )
    trace_id = first_span.get("traceId", uuid.uuid4().hex)
    # Part of a path; a client may send ids that are not hexadecimal
    run_id = "otel-" + re.sub(r"[^0-9A-Za-z_-]", "_", trace_id[:12])

    roots = _find_roots(infos, warnings)
    failed = [i for i in infos.values() if i.failed]
    run_summary = RunSummary(
        run_id=run_id,
        workflow_name=_workflow_name(
            roots, first_resource.get("resource", {}).get("attributes", []),
        ),
        status="failed" if failed else "completed",
        started_at=_ns_to_datetime(min(i.start_ns for i in infos.values())),
        completed_at=_ns_to_datetime(max(i.end_ns for i in infos.values())),
        total_nodes=len(infos),
        completed_nodes=len(infos) - len(failed),
        failed_nodes=len(failed),
        source=source,
    )

    records: list[ExecutionRecord] = []
    artifacts: list[Artifact] = []
    cost_records: list[CostRecord] = []
    outputs: dict[str, str] = {}  # task id → id of its output artifact

    # By start time, so that a parent's output exists before its children
    for info in sorted(infos.values(), key=lambda i: i.start_ns):
        task_id = info.task_id
        parent = infos.get(info.parent_span_id) if info.parent_span_id else None

        def artifact(
            kind: str, type_: str, content: Any, derived_from: list[str], task_id: str = task_id,
        ) -> str:
            artifacts.append(Artifact(
                id=f"{task_id}_{kind}",
                run_id=run_id,
                type=type_,
                content=content,
                lineage=Lineage(produced_by=task_id, derived_from=derived_from),
            ))
            return artifacts[-1].id

        input_refs: list[str] = []
        output_refs: list[str] = []
        call = _LlmCall.from_attrs(info.attrs)
        if call is not None:
            upstream = [outputs[parent.task_id]] if parent and parent.task_id in outputs else []
            if call.input is not None:
                input_refs = [artifact("input", "prompt", call.input, upstream)]
            if call.output is not None:
                output_refs = [
                    artifact("output", "llm_output", call.output, input_refs or upstream),
                ]
                outputs[task_id] = output_refs[0]
            cost = _cost_record(call, run_id, task_id)
            if cost is not None:
                cost_records.append(cost)

        records.append(ExecutionRecord(
            id=f"{run_id}-{task_id}",
            run_id=run_id,
            task_id=task_id,
            parent_task_id=parent.task_id if parent else None,
            agent_id=f"otel://{info.scope_name or 'unknown'}",
            status=TaskStatus.FAILED if info.failed else TaskStatus.COMPLETED,
            input_artifact_refs=input_refs,
            output_artifact_refs=output_refs,
            latency_ms=_ns_to_ms(info.start_ns, info.end_ns),
            timestamp=_ns_to_datetime(info.start_ns),
            trace_id=f"otel-{trace_id}",
            error=(info.raw["status"].get("message") or "Error") if info.failed else None,
        ))

    return OtelImportResult(run_summary, records, artifacts, cost_records, warnings)


def _parse_json_or_str(value: Any) -> Any:
    """Try to parse value as JSON; return raw string if not parseable."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                pass
    return value


# ---------------------------------------------------------------------------
# File-based import: parse OTLP JSON file → convert → write to stores
# ---------------------------------------------------------------------------

def parse_otlp_json(data: str | bytes | dict[str, Any]) -> list[dict[str, Any]]:
    """Parse raw OTLP JSON and return the ``resourceSpans`` list."""
    if isinstance(data, (str, bytes)):
        payload = json.loads(data)
    else:
        payload = data
    spans: list[dict[str, Any]] = payload.get("resourceSpans", [])
    return spans


async def save_trace(
    result: OtelImportResult, exec_store: ExecutionStore, art_store: ArtifactStore,
) -> None:
    """Write a converted trace to the stores; sets the total cost of its run."""
    await exec_store.create_run(result.run_summary)
    for rec in result.records:
        await exec_store.record(rec)
    for art in result.artifacts:
        await art_store.store(art)
    for cost in result.cost_records:
        await exec_store.record_cost(cost)

    total_cost = sum(c.cost for c in result.cost_records)
    if total_cost > 0:
        updated = result.run_summary.model_copy(update={"total_cost": total_cost})
        await exec_store.update_run(updated)
        result.run_summary = updated


async def import_from_file(
    file_path: str,
    exec_store: ExecutionStore,
    art_store: ArtifactStore,
) -> OtelImportResult:
    """Read an OTLP/JSON file, convert, and persist to stores.

    Returns an ``OtelImportResult`` with the produced objects and any warnings.
    """
    with open(file_path, encoding="utf-8") as fh:
        raw = fh.read()

    resource_spans = parse_otlp_json(raw)

    # The whole file becomes one run (the common case: one trace per export).
    # Say so when that merges several traces instead of doing it silently.
    trace_ids = {
        span.get("traceId", "unknown")
        for rs in resource_spans
        for ss in rs.get("scopeSpans", [])
        for span in ss.get("spans", [])
    }
    result = convert_trace(resource_spans)
    if len(trace_ids) > 1:
        result.warnings.append(
            f"file contains {len(trace_ids)} traces; imported as a single run",
        )

    await save_trace(result, exec_store, art_store)
    return result


__all__ = [
    "OtelImportResult",
    "convert_trace",
    "import_from_file",
    "parse_otlp_json",
    "save_trace",
]
