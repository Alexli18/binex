"""The help button must not cover the actions of a page (#216)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def test_help_button_covers_nothing_and_opens_help(page: Page, base_url: str) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(base_url)
    # trial=True makes Playwright check that nothing covers the click point;
    # the old button covered the right edge of "New Run".
    new_run = page.get_by_role("button", name="New Run").first
    expect(new_run).to_be_visible()
    box = new_run.bounding_box()
    assert box is not None
    right_edge = {"x": box["width"] - 4, "y": box["height"] / 2}
    new_run.click(trial=True, position=right_edge, timeout=3000)

    page.get_by_role("button", name="Toggle help panel").click()
    expect(page.get_by_role("heading", name="Starting a Run")).to_be_visible()
