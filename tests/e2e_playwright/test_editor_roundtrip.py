"""E2E: the visual editor changes only what the user changed (#178).

Real browser, real server, real file: the workflow is written where the server
looks for workflows (its working directory, the repo root) and read back.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from tests.e2e_playwright.pages.editor_page import EditorMode, EditorPage

from binex.workflow_spec.loader import load_workflow

pytestmark = pytest.mark.e2e

WORKFLOW = """\
# Keep this comment
name: judged
description: Research with a paid judge
budget:
  max_cost: 1.5
  policy: stop
nodes:
  fetch:
    agent: llm://gpt-4o-mini
    system_prompt: Collect facts
    inputs:
      topic: "${user.topic}"
    outputs: [facts]
    assertions:
      - judge: "Are the facts sourced?"  # paid check
  report:
    agent: llm://gpt-4o-mini
    depends_on: [fetch]
    when: "${fetch.facts} != empty"
    inputs:
      facts: "${fetch.facts}"
    outputs: [text]
"""


@pytest.fixture
def workflow_file() -> Iterator[Path]:
    path = Path.cwd() / f"_e2e_roundtrip_{uuid.uuid4().hex[:8]}.yaml"
    path.write_text(WORKFLOW)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _open(page: Page, editor_page: EditorPage, path: Path) -> None:
    page.goto(f"/editor?file={path.name}")
    expect(editor_page.monaco_locator).to_contain_text("judged")


def _save(page: Page) -> None:
    with page.expect_response(lambda r: r.request.method == "PUT" and r.ok):
        page.keyboard.press("ControlOrMeta+s")


def test_toggle_without_edits_keeps_the_file(
    page: Page, editor_page: EditorPage, workflow_file: Path
) -> None:
    _open(page, editor_page, workflow_file)
    editor_page.switch_mode(EditorMode.VISUAL)
    expect(page.locator(".react-flow__node")).to_have_count(2)
    editor_page.switch_mode(EditorMode.YAML)
    expect(editor_page.monaco_locator).to_contain_text("judged")
    _save(page)
    assert workflow_file.read_text() == WORKFLOW


def test_budget_edit_reaches_the_backend_and_keeps_the_rest(
    page: Page, editor_page: EditorPage, workflow_file: Path
) -> None:
    _open(page, editor_page, workflow_file)
    editor_page.switch_mode(EditorMode.VISUAL)
    page.locator(".react-flow__node", has_text="fetch").click()
    page.get_by_text("Advanced", exact=True).click()
    page.get_by_placeholder("No limit").fill("0.25")
    editor_page.switch_mode(EditorMode.YAML)
    expect(editor_page.monaco_locator).to_contain_text("0.25")
    _save(page)

    paid = '      - judge: "Are the facts sourced?"  # paid check\n'
    expected = WORKFLOW.replace(paid, paid + "    budget: 0.25\n")
    assert workflow_file.read_text() == expected
    spec = load_workflow(str(workflow_file))
    assert spec.nodes["fetch"].budget is not None
    assert spec.nodes["fetch"].budget.max_cost == 0.25


def test_unsaved_yaml_survives_switching_to_visual(
    page: Page, editor_page: EditorPage, workflow_file: Path
) -> None:
    _open(page, editor_page, workflow_file)
    page.evaluate(
        "text => window.monaco.editor.getModels()[0].setValue(text)",
        WORKFLOW.replace("max_cost: 1.5", "max_cost: 2.5"),
    )
    editor_page.switch_mode(EditorMode.VISUAL)
    expect(page.locator(".react-flow__node")).to_have_count(2)
    editor_page.switch_mode(EditorMode.YAML)
    expect(editor_page.monaco_locator).to_contain_text("2.5")


def test_assertions_set_in_the_form_are_accepted_by_the_backend(
    page: Page, editor_page: EditorPage, workflow_file: Path
) -> None:
    _open(page, editor_page, workflow_file)
    editor_page.switch_mode(EditorMode.VISUAL)
    page.locator(".react-flow__node", has_text="fetch").click()
    page.locator("button", has_text="Assertions").click()
    page.get_by_label("Rubric").fill("Is every fact sourced?")
    page.get_by_label("Verdict").select_option("last")
    page.get_by_text("+ Check", exact=True).click()
    page.get_by_label("contains", exact=True).fill("http")
    page.get_by_text("+ Judge", exact=True).click()  # left empty: not written
    editor_page.switch_mode(EditorMode.YAML)
    expect(editor_page.monaco_locator).to_contain_text("http")
    _save(page)

    text = workflow_file.read_text()
    assert "# Keep this comment" in text and "# paid check" in text
    judge, check = load_workflow(str(workflow_file)).nodes["fetch"].assertions
    assert judge.judge == "Is every fact sourced?"
    assert judge.judge_options is not None and judge.judge_options.verdict == "last"
    assert check.contains == "http"

    _open(page, editor_page, workflow_file)
    editor_page.switch_mode(EditorMode.VISUAL)
    page.locator(".react-flow__node", has_text="fetch").click()
    page.locator("button", has_text="Assertions").click()
    expect(page.get_by_label("Rubric")).to_have_value("Is every fact sourced?")
