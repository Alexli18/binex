"""E2E: `binex eval run` results appear on the Eval page (#177).

Runs the real command and its own server in a temporary directory, so the
results do not land in the store of the shared test server.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from tests.e2e_playwright.private_server import private_server

pytestmark = pytest.mark.e2e

SUITE = Path(__file__).parents[2] / "examples" / "eval" / "research-eval.yaml"


@pytest.fixture
def eval_server(tmp_path: Path) -> Iterator[str]:
    with private_server(tmp_path, [["eval", "run", str(SUITE)]]) as url:
        yield url


def test_stored_execution_is_shown(eval_server: str, page: Page) -> None:
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    page.goto(f"{eval_server}/eval")

    # The name is also an option of the suite filter
    name = page.get_by_text("research-pipeline-eval", exact=True)
    expect(name.and_(page.locator("div"))).to_be_visible()
    expect(page.get_by_label("Suite")).to_contain_text("research-pipeline-eval")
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
