"""A question of a CAO agent in the web UI (#229).

Real app, orchestrator, SQLite and HTTP; a local server stands in for CAO.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from binex.stores.backends.filesystem import FilesystemArtifactStore
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.api.events import event_bus
from binex.ui.run_tasks import run_tasks
from binex.ui.server import create_app

FLOW = """\
name: ask
nodes:
  agent:
    agent: cao://helper
    system_prompt: Do it
    outputs: [out]
    cao: {max_human_prompts: 2, min_wait_seconds: 1}
"""


class CaoServer:
    """Its agent asks ``questions`` one after another, then finishes."""

    def __init__(self, questions: int) -> None:
        self.messages: list[str] = []  # the task, then the answers
        self.polls_while_asking = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if "/output" in self.path:
                    return self._send({"output": "all done" if outer.messages else ""})
                asking = 1 <= len(outer.messages) <= questions
                outer.polls_while_asking += asking
                status = "waiting_user_answer" if asking else "completed"
                if outer.busy:  # working on the answer for one poll
                    outer.busy, status = False, "processing"
                return self._send({"status": status})

            def do_POST(self) -> None:
                url = urlsplit(self.path)
                if url.path.endswith("/input"):
                    outer.messages.append(parse_qs(url.query)["message"][0])
                    outer.busy = True
                self._send({"id": "term_1", "name": "s"})

            def do_DELETE(self) -> None:
                self._send({})

        self.busy = False
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._http.server_port}"

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def cao(request: pytest.FixtureRequest, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> Iterator[CaoServer]:
    server = CaoServer(questions=request.param)
    (tmp_path / "helper.md").write_text("# helper")
    monkeypatch.setenv("BINEX_CAO_SERVER_URL", server.url)
    monkeypatch.setenv("BINEX_CAO_AGENT_STORE", str(tmp_path))
    yield server
    server.close()


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("binex.ui.api.runs._get_stores", lambda: (
        SqliteExecutionStore(str(tmp_path / "binex.db")),
        FilesystemArtifactStore(str(tmp_path / "artifacts")),
    ))
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await run_tasks.cancel_all(timeout=10)


@pytest.mark.parametrize("cao", [2], indirect=True)
async def test_the_node_waits_for_each_answer(
    cao: CaoServer, client: httpx.AsyncClient, tmp_path: Path,
) -> None:
    (tmp_path / "flow.yaml").write_text(FLOW)
    started = await client.post(
        "/api/v1/runs", json={"workflow_path": str(tmp_path / "flow.yaml")},
    )
    run_id = started.json()["run_id"]
    events = event_bus.subscribe(run_id)

    async def question() -> int:
        while True:
            event = await events.get()
            assert event["type"] != "node:failed", event
            if event["type"] == "cao:waiting_input":
                number: int = event["prompt_number"]
                return number

    for number, answer in enumerate(["yes", "no"], start=1):
        assert await asyncio.wait_for(question(), 20) == number
        seen = cao.polls_while_asking
        while cao.polls_while_asking < seen + 2:  # it goes on asking the server
            await asyncio.sleep(0.05)
        sent = await client.post(
            "/api/v1/cao/terminals/term_1/input", json={"message": answer},
        )
        assert sent.status_code == 200

    async with asyncio.timeout(20):
        while (run := (await client.get(f"/api/v1/runs/{run_id}")).json())["status"] == "running":
            await asyncio.sleep(0.05)
    assert run["status"] == "completed"
    assert cao.messages == ["Do it", "yes", "no"]
