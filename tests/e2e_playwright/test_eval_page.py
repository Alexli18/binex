"""E2E: `binex eval run` results appear on the Eval page (#177).

Runs the real command and its own server in a temporary directory, so the
results do not land in the store of the shared test server.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e

SUITE = Path(__file__).parents[2] / "examples" / "eval" / "research-eval.yaml"
BINEX = [sys.executable, "-m", "binex"]


@pytest.fixture
def eval_server(tmp_path: Path) -> Iterator[str]:
    env = {**os.environ, "BINEX_STORE_PATH": str(tmp_path / ".binex")}
    done = subprocess.run(
        [*BINEX, "eval", "run", str(SUITE)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen(
        [*BINEX, "ui", "--port", str(port), "--no-browser"],
        cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                urllib.request.urlopen(url, timeout=2).close()
                break
            except (urllib.error.URLError, OSError):
                if server.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("server did not start: " + (tmp_path / "server.log").read_text())
                time.sleep(0.2)
        yield url
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        log.close()


def test_stored_execution_is_shown(eval_server: str, page: Page) -> None:
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    page.goto(f"{eval_server}/eval")

    expect(page.get_by_text("research-pipeline-eval")).to_be_visible()
    for case_id in ("quantum-computing", "climate-science", "ai-safety"):
        expect(page.get_by_role("row").filter(has_text=case_id)).to_contain_text("NO BASELINE")
    expect(page.get_by_role("alert")).to_have_count(0)

    # The case opens into its asserts and a link to its run (#179)
    summary = page.get_by_role("region", name="Execution summary")
    expect(summary).to_contain_text("100% (3/3 cases)")
    expect(summary).to_contain_text("1 passed")
    page.get_by_role("button", name="ai-safety").click()
    expect(page.get_by_role("listitem").filter(has_text="not_contains")).to_contain_text("passed")
    page.get_by_role("link", name="Open run").click()
    page.wait_for_url(f"{eval_server}/runs/run_*")
