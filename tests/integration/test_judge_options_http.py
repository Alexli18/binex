"""#171 through the public CLI and real HTTP: LiteLLM and its SDK client run for
real against a local OpenAI-compatible server. Nothing in Binex is stubbed."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli

RATE_LIMITED = 429


class JudgeServer:
    """Answers with ``reply(request_number, body)``: a status code or
    ``(content, finish_reason)``."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.reply: Callable[[int, dict], int | tuple[str | None, str]] = (
            lambda n, body: ("PASS: ok", "stop")
        )
        lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                with lock:
                    outer.bodies.append(body)
                    answer = outer.reply(len(outer.bodies), body)
                if isinstance(answer, int):
                    payload: dict = {"error": {"message": "slow down"}}
                    self.send_response(answer)
                    self.send_header("Retry-After", "0")
                else:
                    payload = {
                        "id": "x", "object": "chat.completion", "created": 1, "model": "judge",
                        "choices": [{
                            "index": 0, "finish_reason": answer[1],
                            "message": {"role": "assistant", "content": answer[0]},
                        }],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                    }
                    self.send_response(200)
                data = json.dumps(payload).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._http.server_port}"

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()
        self._thread.join(5)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[JudgeServer]:
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    srv = JudgeServer()
    try:
        yield srv
    finally:
        srv.close()


# nvidia_nim is the provider for which LiteLLM ignores a plain max_retries=0.
def _calibrate(tmp_path: Path, judge: str, *, items: int = 1):
    path = tmp_path / "cal.yaml"
    rows = "".join(f"  - {{id: i{n}, output: thanks, label: pass}}\n" for n in range(items))
    path.write_text(f"name: c\njudge: {judge}\nitems:\n{rows}")
    result = CliRunner().invoke(cli, ["eval", "calibrate", str(path), "--yes", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout), result.stderr


def _node(url: str, extra: str = "") -> str:
    return (f"{{judge: polite, judge_model: nvidia_nim/judge, "
            f"judge_options: {{api_base: '{url}'{extra}}}}}")


def _suite(url: str, extra: str = "") -> str:
    return (f"{{type: llm_judge, prompt: polite, model: nvidia_nim/judge, "
            f"options: {{api_base: '{url}'{extra}}}}}")


def test_calibrate_retries_429_and_reports_it(server: JudgeServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: RATE_LIMITED if n < 3 else ("PASS: ok", "stop")
    data, stderr = _calibrate(tmp_path, _node(server.url))
    assert data["confusion"]["tp"] == 1
    assert len(server.bodies) == 3
    assert data["spend"]["retries"] == 2 and data["spend"]["calls"] == 1
    assert "2 retried request(s)" in stderr


@pytest.mark.parametrize("judge", [_node, _suite])
def test_attempts_are_the_real_number_of_requests(
    server: JudgeServer, tmp_path: Path, judge,
) -> None:
    server.reply = lambda n, body: RATE_LIMITED
    data, _ = _calibrate(tmp_path, judge(server.url, ", max_attempts: 2"))
    assert len(server.bodies) == 2  # not 6: the SDK client must not retry as well
    assert data["error"]["pass"] == 1
    assert "slow down" in data["undecided"][0]["reason"]


def test_options_are_in_the_request_body(server: JudgeServer, tmp_path: Path) -> None:
    extra = ", max_tokens: 99, extra_body: {chat_template_kwargs: {enable_thinking: false}}"
    _calibrate(tmp_path, _node(server.url, extra))
    body = server.bodies[0]
    assert body["max_tokens"] == 99
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "max_retries" not in body


@pytest.mark.parametrize("judge, text", [
    (_node, "A PASS needs thanks, which are here.\nPASS: thanks"),
    (_suite, 'Thanks are here.\n{"reason": "thanks", "verdict": "pass"}'),
])
def test_reasoning_first_verdict(server: JudgeServer, tmp_path: Path, judge, text: str) -> None:
    server.reply = lambda n, body: (text, "stop")
    data, _ = _calibrate(tmp_path, judge(server.url, ", verdict: last"))
    assert data["confusion"]["tp"] == 1


def test_rpm_spaces_real_requests(server: JudgeServer, tmp_path: Path) -> None:
    import time

    started = time.monotonic()
    data, stderr = _calibrate(tmp_path, _node(server.url, ", rpm: 120"), items=4)
    assert data["decided"] == 4
    assert time.monotonic() - started >= 1.5  # 3 gaps of 0.5 s, although --parallel is 4
    assert "Rate limit: 120 requests/min" in stderr


def test_binex_run_truncated_judge_blocks_the_node(server: JudgeServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: (None, "length")
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: judged\nnodes:\n  n1:\n    agent: local://echo\n    outputs: [result]\n"
        f"    assertions:\n      - {_node(server.url)}\n"
    )
    result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exit_code != 0, result.output
    db = next((tmp_path / "store").rglob("*.db"))
    con = sqlite3.connect(db)
    try:
        error, = con.execute("SELECT error FROM execution_records").fetchone()
        cost_rows, = con.execute(
            "SELECT count(*) FROM cost_records WHERE source='judge'"
        ).fetchone()
    finally:
        con.close()
    assert error.startswith("assertion error: ") and "empty_or_truncated_reply" in error
    assert cost_rows == 1  # billed, so recorded, although the reply was unusable


def test_eval_run_uses_the_options(server: JudgeServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: (
        RATE_LIMITED if n == 1 else ('{"reason": "ok", "verdict": "pass"}', "stop")
    )
    (tmp_path / "flow.yaml").write_text(
        "name: w\nnodes:\n  n1:\n    agent: local://echo\n    outputs: [result]\n"
    )
    suite = tmp_path / "suite.yaml"
    suite.write_text(
        "name: s\nworkflow: flow.yaml\ncases:\n  - id: c\n    asserts:\n"
        f"      - {_suite(server.url, ', verdict: last')}\n"
    )
    result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["cases"][0]["assert_results"][0]["status"] == "passed"
    assert len(server.bodies) == 2


def test_mistyped_option_is_a_load_error(tmp_path: Path) -> None:
    path = tmp_path / "cal.yaml"
    path.write_text(f"name: c\njudge: {_node('http://x', ', max_token: 5')}\n"
                    "items:\n  - {id: a, output: x, label: pass}\n")
    result = CliRunner().invoke(cli, ["eval", "calibrate", str(path), "--yes"])
    assert result.exit_code == 2 and "max_token" in result.output
