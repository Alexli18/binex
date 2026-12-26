"""A local OpenAI-compatible server, for tests that run LiteLLM for real."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class OpenAIServer:
    """Answers with ``reply(request_number, body)``: a status code or
    ``(content, finish_reason)``."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.keys: list[str] = []  # the API key of each request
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
                    key = self.headers.get("Authorization", "")
                    outer.keys.append(key.removeprefix("Bearer "))
                    number = len(outer.bodies)
                answer = outer.reply(number, body)  # may wait: requests run side by side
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
