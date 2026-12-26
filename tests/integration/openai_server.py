"""A local OpenAI-compatible server, for tests that run LiteLLM for real."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class OpenAIServer:
    """Answers with ``reply(request_number, body)``: a status code,
    ``(content, finish_reason)``, or a message as a dict, for tool calls."""

    def __init__(self, model: str = "judge") -> None:
        self.bodies: list[dict] = []
        self.keys: list[str] = []  # the API key of each request
        self.reply: Callable[[int, dict], int | dict | tuple[str | None, str]] = (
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
                    if isinstance(answer, dict):
                        message, reason = {"role": "assistant", "content": None, **answer}, "stop"
                    else:
                        message, reason = {"role": "assistant", "content": answer[0]}, answer[1]
                    stream = bool(body.get("stream"))
                    payload = {
                        "id": "x", "created": 1, "model": model,
                        "object": "chat.completion" + (".chunk" if stream else ""),
                        "choices": [{
                            "index": 0, "finish_reason": reason,
                            ("delta" if stream else "message"): message,
                        }],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                    }
                    self.send_response(200)
                data = json.dumps(payload).encode()
                kind = "application/json"
                if body.get("stream") and not isinstance(answer, int):
                    data, kind = b"data: " + data + b"\n\ndata: [DONE]\n\n", "text/event-stream"
                self.send_header("Content-Type", kind)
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
