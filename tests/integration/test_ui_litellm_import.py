"""The web server must not import litellm on its event loop: the first import
takes seconds, and every other request waits meanwhile.

Each case needs a fresh interpreter. The check is on the importing thread, not
on time.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROBE = '''\
import asyncio, json, sys, threading
import httpx

importers = []

class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "litellm":
            importers.append(threading.current_thread() is threading.main_thread())
        return None

sys.meta_path.insert(0, Watch())
from binex.models.execution import RunSummary
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.server import create_app

async def main():
    store = SqliteExecutionStore(sys.argv[1])
    for run_id in ("a", "b"):
        await store.create_run(RunSummary(
            run_id=run_id, workflow_name="w", workflow_path="w.yaml", status="failed",
            total_nodes=1))
    await store.close()
    assert importers == [], "loaded before any request"
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        method, path, body = sys.argv[2:]
        await client.request(method, "/api/v1" + path, json=json.loads(body))
        await asyncio.sleep(0.2)
    print(json.dumps(importers))

asyncio.run(main())
'''


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/system/doctor", "null"),
    ("POST", "/runs", '{"workflow_path": "w.yaml"}'),
    ("POST", "/runs/replay", '{"run_id": "a", "from_step": "n", "workflow_path": "w.yaml"}'),
    ("POST", "/runs/a/resume", "{}"),
    ("POST", "/runs/a/calls/c/replay", "{}"),
    ("POST", "/diff", '{"run_a": "a", "run_b": "b", "semantic": true}'),
    ("POST", "/eval/calibration-estimate", '{"file": "c.yaml"}'),
    ("POST", "/bisect", '{"good_run": "a", "bad_run": "b", "semantic": true}'),
])
def test_litellm_is_imported_off_the_event_loop(
    tmp_path: Path, method: str, path: str, body: str,
) -> None:
    (tmp_path / "w.yaml").write_text(
        "name: w\nnodes:\n  n: {agent: 'llm://ollama/none', outputs: [o]}\n")
    (tmp_path / "c.yaml").write_text(
        "name: c\njudge: {judge: ok, judge_model: ollama/none}\n"
        "items: [{id: a, output: b, label: pass}]\n")
    env = {**os.environ, "BINEX_STORE_PATH": str(tmp_path / ".binex")}
    done = subprocess.run(
        [sys.executable, "-c", PROBE, str(tmp_path / ".binex" / "binex.db"), method, path, body],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "[false]", done.stderr
