"""`binex collect` as a real process: what happens to traces when it stops (#238)."""

from __future__ import annotations

import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

ROOT, CHILD = "", "c" * 16


@contextmanager
def _collector(store: Path) -> Iterator[tuple[subprocess.Popen[bytes], httpx.Client]]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "binex", "collect", "--port", str(port)],
        env={**os.environ, "BINEX_STORE_PATH": str(store)},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
            for _ in range(200):
                try:
                    client.get("/health")
                    break
                except httpx.TransportError:
                    time.sleep(0.1)
            yield process, client
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def _span(trace: str, parent: str) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": trace * 32, "spanId": "b" * 16, "parentSpanId": parent, "name": "step",
        "startTimeUnixNano": "1000000000", "endTimeUnixNano": "2000000000",
        "attributes": [{"key": "gen_ai.prompt", "value": {"stringValue": "hi"}}],
    }]}]}]}


def test_ctrl_c_stores_the_pending_traces(tmp_path: Path) -> None:
    with _collector(tmp_path) as (process, client):
        client.post("/v1/traces", json=_span("1", ROOT)).raise_for_status()
        client.post("/v1/traces", json=_span("2", CHILD)).raise_for_status()
        assert client.get("/health").json()["pending_traces"] == 2
        process.send_signal(signal.SIGINT)
        process.wait(timeout=30)

    with sqlite3.connect(tmp_path / "binex.db") as db:
        runs = dict(db.execute(
            "SELECT runs.status, count(*) FROM runs"
            " JOIN execution_records ON runs.run_id = execution_records.run_id"
            " GROUP BY runs.status",
        ).fetchall())
    # The root span ends a trace; without it more spans were still to come
    assert runs == {"completed": 1, "partial": 1}
