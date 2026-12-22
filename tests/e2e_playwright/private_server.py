"""A `binex ui` server of a test's own, with its own directory and store."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

BINEX = [sys.executable, "-m", "binex"]


@contextmanager
def private_server(cwd: Path, prepare: Sequence[list[str]] = ()) -> Iterator[str]:
    """Run the *prepare* binex commands in *cwd*, then serve it; yields the URL."""
    env = {**os.environ, "BINEX_STORE_PATH": str(cwd / ".binex")}
    for args in prepare:
        done = subprocess.run(
            [*BINEX, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
        )
        assert done.returncode == 0, done.stdout + done.stderr

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log_path = cwd / "server.log"
    with log_path.open("w") as log:
        server = subprocess.Popen(
            [*BINEX, "ui", "--port", str(port), "--no-browser"],
            cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    urllib.request.urlopen(url, timeout=2).close()
                    break
                except (urllib.error.URLError, OSError):
                    if server.poll() is not None or time.monotonic() > deadline:
                        pytest.fail("server did not start: " + log_path.read_text())
                    time.sleep(0.2)
            yield url
        finally:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
