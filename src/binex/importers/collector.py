"""Live OTel collector — receives OTLP/JSON (and optionally protobuf) spans
over HTTP, buffers per-trace, and finalises into Binex stores.

HTTP endpoints:
  POST /v1/traces   — OTLP ingest (JSON always; protobuf if deps available)
  GET  /health      — liveness probe

Finalisation triggers (per trace buffer):
  - Root span received AND quiet period (default 10 s) since last span arrival
  - Hard timeout (default 300 s) regardless — status set to "partial"
  - Shutdown — status set to "partial" unless the root span was received
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

# fastapi is a core dependency (pyproject `dependencies`), no import guard.
from fastapi import FastAPI, HTTPException, Request, Response  # noqa: F401
from fastapi.responses import JSONResponse

from binex.browser_guard import RefuseBrowsers

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Per-trace in-memory buffer
# ---------------------------------------------------------------------------


@dataclass
class TraceBuffer:
    """Accumulates spans for a single trace until finalisation."""

    trace_id: str
    spans: list[dict[str, Any]] = field(default_factory=list)
    root_seen: bool = False
    resource_attrs: list[dict[str, Any]] = field(default_factory=list)
    scope_name: str = ""
    last_activity: float = field(default_factory=time.monotonic)
    created_at: float = field(default_factory=time.monotonic)


# Late spans of a finalised trace are refused by its id; so many ids are kept
_KNOWN_TRACES = 10_000


class TraceCollector:
    """Buffers spans per trace and writes finished traces to the stores."""

    def __init__(
        self, exec_store: Any, art_store: Any, quiet_period: float, hard_timeout: float,
    ) -> None:
        self._exec_store = exec_store
        self._art_store = art_store
        self._quiet_period = quiet_period
        self._hard_timeout = hard_timeout
        self._buffers: dict[str, TraceBuffer] = {}
        self._finalized: dict[str, None] = {}  # ids of the latest ones, oldest first
        self._finalized_count = 0
        self._stopping = asyncio.Event()
        self._lock = asyncio.Lock()

    async def add(self, resource_spans: list[dict[str, Any]]) -> int:
        """Buffer the spans; returns how many were accepted."""
        accepted = 0
        async with self._lock:
            for rs in resource_spans:
                resource_attrs = rs.get("resource", {}).get("attributes", [])
                for ss in rs.get("scopeSpans", []):
                    scope_name = ss.get("scope", {}).get("name", "")
                    for span in ss.get("spans", []):
                        accepted += self._add_span(span, resource_attrs, scope_name)
        return accepted

    def _add_span(
        self, span: dict[str, Any], resource_attrs: list[dict[str, Any]], scope_name: str,
    ) -> bool:
        """Buffer one span; False if its trace is already finalised."""
        trace_id = span.get("traceId", "unknown")
        if trace_id in self._finalized:
            return False
        if trace_id not in self._buffers:
            self._buffers[trace_id] = TraceBuffer(
                trace_id=trace_id, resource_attrs=resource_attrs, scope_name=scope_name,
            )
        buf = self._buffers[trace_id]
        buf.spans.append(span)
        buf.last_activity = time.monotonic()
        parent = span.get("parentSpanId", "")
        if not parent or set(parent) == {"0"}:
            buf.root_seen = True
        return True

    async def counts(self) -> tuple[int, int]:
        """Number of pending and of finalised traces."""
        async with self._lock:
            return len(self._buffers), self._finalized_count

    async def watch(self) -> None:
        """Finalise traces as they become due, and the pending ones after :meth:`stop`."""
        poll_interval = min(1.0, self._quiet_period / 2) if self._quiet_period > 0 else 0.05
        while True:
            stopping = self._stopping.is_set()  # then this is the last pass
            for trace_id, partial in await self._due():
                await self._finalise(trace_id, partial=partial)
            if stopping:
                return
            try:
                await asyncio.wait_for(self._stopping.wait(), poll_interval)
            except TimeoutError:
                pass

    def stop(self) -> None:
        """Let :meth:`watch` store what is pending and return."""
        self._stopping.set()

    async def _due(self) -> list[tuple[str, bool]]:
        """Traces to finalise now, each with whether it is only partial."""
        now = time.monotonic()
        due: list[tuple[str, bool]] = []
        async with self._lock:
            for trace_id, buf in self._buffers.items():
                if self._stopping.is_set():
                    due.append((trace_id, not buf.root_seen))
                elif now - buf.created_at >= self._hard_timeout:
                    due.append((trace_id, True))
                elif buf.root_seen and now - buf.last_activity >= self._quiet_period:
                    due.append((trace_id, False))
        return due

    async def _finalise(self, trace_id: str, partial: bool = False) -> None:
        """Convert the buffered spans and write them to the stores."""
        async with self._lock:
            buf = self._buffers.pop(trace_id, None)
            if buf is None:
                return
            self._finalized[trace_id] = None
            self._finalized_count += 1
            if len(self._finalized) > _KNOWN_TRACES:
                del self._finalized[next(iter(self._finalized))]

        from binex.importers.otel import convert_trace, save_trace

        resource_spans = [{
            "resource": {"attributes": buf.resource_attrs},
            "scopeSpans": [{"scope": {"name": buf.scope_name}, "spans": buf.spans}],
        }]
        try:
            # In a thread: pricing may import litellm and fetch a price list
            result = await asyncio.to_thread(
                convert_trace, resource_spans,
                source="otel-collector-partial" if partial else "otel-import",
            )
            if partial:
                result.run_summary = result.run_summary.model_copy(
                    update={"status": "partial"}
                )
                result.warnings.append("Trace finalised by hard timeout or shutdown (partial).")

            await save_trace(result, self._exec_store, self._art_store)

            for w in result.warnings:
                logger.warning("Collector [%s]: %s", trace_id, w)
            logger.info(
                "Finalised trace %s → run %s (%d nodes, %d artifacts, partial=%s)",
                trace_id, result.run_summary.run_id, len(result.records),
                len(result.artifacts), partial,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Error finalising trace %s", trace_id)


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------


def _as_otlp_json(payload: dict[str, Any]) -> dict[str, Any]:
    """OTLP/JSON writes ids in hexadecimal, unlike protobuf's own JSON (base64)."""
    for resource in payload.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                for key in ("traceId", "spanId", "parentSpanId"):
                    if key in span:
                        span[key] = base64.b64decode(span[key]).hex()
    return payload


async def _read_payload(request: Request) -> Any:
    """The OTLP request as a mapping, from JSON or protobuf."""
    content_type = request.headers.get("content-type", "application/json")
    if "application/x-protobuf" not in content_type and "application/grpc" not in content_type:
        try:
            return await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"JSON decode error: {exc}")

    try:
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
        pb = ExportTraceServiceRequest()
        pb.ParseFromString(await request.body())
        from google.protobuf import json_format  # type: ignore[import-untyped]

        return _as_otlp_json(json_format.MessageToDict(pb, use_integers_for_enums=True))
    except ImportError:
        raise HTTPException(
            status_code=415,
            detail=(
                "Protobuf decoding requires 'opentelemetry-proto'. "
                "Install it with: pip install binex[telemetry] "
                "or send JSON with Content-Type: application/json"
            ),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Protobuf decode error: {exc}")


def create_collector_app(
    exec_store: Any,
    art_store: Any,
    quiet_period: float = 10.0,
    hard_timeout: float = 300.0,
) -> Any:
    """Return a FastAPI app that collects OTLP spans and finalises traces.

    On shutdown it stores the pending traces and closes *exec_store*.

    Args:
        exec_store: ExecutionStore instance for persisting runs/records.
        art_store: ArtifactStore instance for persisting artifacts.
        quiet_period: Seconds of inactivity after root span before finalising.
        hard_timeout: Maximum seconds before force-finalising with "partial".
    """
    collector = TraceCollector(exec_store, art_store, quiet_period, hard_timeout)

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(collector.watch())
        try:
            yield
        finally:
            collector.stop()
            try:
                await task
            finally:
                await exec_store.close()

    app = FastAPI(title="Binex OTel Collector", version="1.0.0", lifespan=_lifespan)
    app.add_middleware(RefuseBrowsers)

    @app.post("/v1/traces")
    async def receive_traces(request: Request) -> JSONResponse:
        payload = await _read_payload(request)
        return JSONResponse({"accepted": await collector.add(payload.get("resourceSpans", []))})

    @app.get("/health")
    async def health() -> JSONResponse:
        pending, finalized = await collector.counts()
        return JSONResponse({
            "status": "ok",
            "pending_traces": pending,
            "finalized_traces": finalized,
        })

    return app


__all__ = ["TraceBuffer", "TraceCollector", "create_collector_app"]
