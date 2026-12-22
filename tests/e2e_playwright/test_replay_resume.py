"""E2E: resume a cancelled run, then replay it past an edited node (#183)."""

from __future__ import annotations

import json
import re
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
  first:
    agent: local://echo
    inputs: {data: one}
    outputs: [out]
  question:
    agent: human://input
    system_prompt: Go on?
    depends_on: [first]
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


def _run_id(page: Page) -> str:
    return page.url.split("/runs/")[1].split("/")[0]


def _answer_and_wait(page: Page) -> str:
    """Answer the question of the live run; returns the run id."""
    expect(page.get_by_text("Input Required")).to_be_visible()
    run_id = _run_id(page)
    page.locator("textarea").fill("yes")
    page.get_by_role("button", name="Submit").click()
    page.wait_for_url(re.compile(rf"/runs/{run_id}$"))
    return run_id


def test_resume_then_replay(server: str, page: Page, tmp_path: Path) -> None:
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    page.goto(f"{server}/editor?file=ask.yaml")
    page.get_by_test_id("editor-run-btn").click()
    expect(page.get_by_text("Input Required")).to_be_visible()
    first_run = _run_id(page)
    page.get_by_role("button", name="Cancel run", exact=True).click()
    page.wait_for_url(f"{server}/runs/{first_run}")

    page.get_by_role("button", name="Resume").click()
    page.wait_for_url(re.compile(rf"/runs/(?!{first_run})[^/]+/live"))
    resumed = _answer_and_wait(page)
    expect(page.get_by_role("link", name=first_run)).to_be_visible()
    expect(page.get_by_role("button", name="Resume")).to_have_count(0)
    run = _get(f"{server}/api/v1/runs/{resumed}")
    assert (run["status"], run["resumed_from"]) == ("completed", first_run)
    records = _get(f"{server}/api/v1/runs/{resumed}/records")["records"]
    assert next(r for r in records if r["task_id"] == "first")["latency_ms"] == 0  # reused

    # An edited node before the replayed one: named, and replayed only on demand
    (tmp_path / "ask.yaml").write_text(FLOW.replace("data: one", "data: two"))
    page.get_by_role("tab", name="debug").click()
    page.get_by_text("question", exact=True).first.click()
    page.get_by_role("button", name="Replay").first.click()
    page.get_by_role("button", name="Replay from this node").click()
    # The editor opened above leaves Monaco's own empty alerts on the page.
    drift = page.get_by_role("alert").filter(has_text="since this run: first.")
    expect(drift).to_be_visible()
    page.get_by_role("button", name="Replay anyway").click()
    page.wait_for_url(re.compile(rf"/runs/(?!{resumed})[^/]+/live"))
    replayed = _answer_and_wait(page)
    expect(page.get_by_text("Replayed from")).to_contain_text(f"{resumed} at question")
    assert _get(f"{server}/api/v1/runs/{replayed}")["forked_at_step"] == "question"


VARS_FLOW = """\
name: vars
nodes:
  only:
    agent: local://echo
    inputs: {topic: "${user.topic}"}
    outputs: [out]
"""


def test_rerun_offers_the_variables_of_the_run(page: Page, tmp_path: Path) -> None:
    (tmp_path / "vars.yaml").write_text(VARS_FLOW)
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    with private_server(tmp_path, [["run", "vars.yaml", "--var", "topic=black cats"]]) as url:
        first = _get(f"{url}/api/v1/runs")["runs"][0]["run_id"]
        page.goto(f"{url}/runs/{first}")
        page.get_by_role("button", name="Re-run").click()
        expect(page.get_by_label("topic")).to_have_value("black cats")
        page.get_by_label("topic").fill("dogs")
        page.get_by_role("button", name="Run", exact=True).click()
        page.wait_for_url(re.compile(rf"/runs/(?!{first})[^/]+$"))
        rerun = _run_id(page)
        assert _get(f"{url}/api/v1/runs/{rerun}/variables") == {
            "variables": [{"name": "topic", "value": "dogs"}],
        }


def test_editor_and_new_run_ask_for_the_variables(page: Page, tmp_path: Path) -> None:
    (tmp_path / "vars.yaml").write_text(VARS_FLOW)
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")

    def give(topic: str) -> None:
        run = page.get_by_role("dialog").get_by_role("button", name="Run", exact=True)
        expect(run).to_be_disabled()  # never starts with the placeholder
        page.get_by_label("topic").fill(topic)
        run.click()
        page.wait_for_url(re.compile(r"/runs/run_[^/]+"))
        assert _get(f"{url}/api/v1/runs/{_run_id(page)}/variables") == {
            "variables": [{"name": "topic", "value": topic}],
        }

    with private_server(tmp_path) as url:
        page.goto(f"{url}/editor?file=vars.yaml")
        page.get_by_test_id("editor-run-btn").click()
        # Radix ignores Escape until the render after the dialog appears, which sets this
        expect(page.get_by_role("dialog")).to_have_attribute(
            "style", re.compile("pointer-events: auto"))
        page.keyboard.press("Escape")  # changed my mind: nothing starts
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert _get(f"{url}/api/v1/runs")["runs"] == []
        page.get_by_test_id("editor-run-btn").click()
        give("cats")

        page.goto(url)
        page.get_by_role("button", name="New Run").first.click()
        page.get_by_label("Workflow", exact=True).select_option("vars.yaml")
        page.get_by_role("button", name="Start Run").click()
        give("dogs")
