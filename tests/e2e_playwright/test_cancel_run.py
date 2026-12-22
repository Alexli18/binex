"""E2E: Cancel stops a run that is waiting for the user (#182)."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from tests.e2e_playwright.private_server import private_server

pytestmark = pytest.mark.e2e

FLOW = """\
name: ask
nodes:
  question:
    agent: human://input
    system_prompt: What next?
    outputs: [answer]
  after:
    agent: local://echo
    depends_on: [question]
    outputs: [out]
"""


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    (tmp_path / "ask.yaml").write_text(FLOW)
    with private_server(tmp_path) as url:
        yield url


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as resp:
        return json.load(resp)


def test_cancel_from_the_question_dialog(server: str, page: Page) -> None:
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    page.goto(f"{server}/editor?file=ask.yaml")
    page.get_by_test_id("editor-run-btn").click()

    # The question was published before this page connected, and is shown anyway
    expect(page.get_by_text("Input Required")).to_be_visible()
    run_id = page.url.split("/runs/")[1].split("/")[0]

    # It survives a reload, and covers the page, so it has its own Cancel
    page.reload()
    expect(page.get_by_text("Input Required")).to_be_visible()
    page.get_by_role("button", name="Cancel run", exact=True).click()

    expect(page.get_by_text("Input Required")).to_have_count(0)
    page.wait_for_url(f"{server}/runs/{run_id}")
    run = _get(f"{server}/api/v1/runs/{run_id}")
    assert (run["status"], run["completed_nodes"]) == ("cancelled", 0)
    assert _get(f"{server}/api/v1/runs/{run_id}/prompts") == {"prompts": []}
