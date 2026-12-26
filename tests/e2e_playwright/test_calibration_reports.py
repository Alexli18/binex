"""E2E: a saved judge calibration report on the Eval page (#180)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect
from tests.e2e_playwright.private_server import private_server
from tests.integration.openai_server import OpenAIServer

from binex.eval.calibration import (
    CalibrationVerdict,
    compute_metrics,
    file_hash,
    judged_items,
    load_calibration_set,
    stored_report,
)
from binex.stores.backends.sqlite import SqliteExecutionStore

pytestmark = pytest.mark.e2e

SET = """\
name: polite-judge
judge: {judge: The answer must be polite., judge_model: gpt-4o-mini, judge_options: {rpm: 10}}
items:
  - {id: thanks, output: "Thank you, here is the answer.", label: pass, split: test}
  - {id: curt, output: "Sure. See the manual.", label: pass, split: test}
  - {id: odd, output: "zzz", label: fail, split: test}
"""


def _seed(cwd: Path) -> None:
    """What `eval calibrate` stores, with the judge's verdicts given."""
    path = cwd / "polite.yaml"
    path.write_text(SET)
    cal = load_calibration_set(path)
    verdicts = [
        CalibrationVerdict("thanks", "pass", "passed", "polite"),
        CalibrationVerdict("curt", "pass", "failed", "dismissive"),
        CalibrationVerdict("odd", "fail", "unknown", "unreadable"),
    ]
    report = {
        "name": cal.name, "judge_kind": cal.kind, "model": cal.model, "split": "test",
        **compute_metrics(verdicts),
        "spend": {"calls": 3, "retries": 0, "cost": 0.000123},
    }

    async def save() -> None:
        store = SqliteExecutionStore(str(cwd / ".binex" / "binex.db"))
        try:
            await store.save_calibration_report(
                stored_report(cal, report, path=path, digest=file_hash(path)),
                judged_items(cal.items, verdicts),
            )
        finally:
            await store.close()

    # Playwright's own event loop runs in this thread.
    with ThreadPoolExecutor(1) as pool:
        pool.submit(asyncio.run, save()).result()


@pytest.fixture
def calibration_server(tmp_path: Path) -> Iterator[str]:
    _seed(tmp_path)
    with private_server(tmp_path) as url:
        yield url


def test_saved_report_is_shown(calibration_server: str, page: Page) -> None:
    page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
    page.goto(f"{calibration_server}/eval")
    page.get_by_role("tab", name="Calibration").click()

    expect(page).to_have_url(f"{calibration_server}/eval?tab=calibration")
    expect(page.get_by_role("note")).to_contain_text("Do not tune the rubric")
    expect(page.get_by_text("Coverage: 2 of 3 decided")).to_be_visible()
    expect(page.get_by_text("no such items were decided")).to_have_count(1)
    differ = page.get_by_role("region", name="Disagreements")
    expect(differ.get_by_role("listitem")).to_have_count(1)
    expect(differ).to_contain_text("Sure. See the manual.")
    expect(page.get_by_role("region", name="Not decided")).to_contain_text("odd")


def test_calibration_is_started_and_followed_from_the_page(
    tmp_path: Path, page: Page, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#201: estimate, start, reload in the middle, report."""
    release = threading.Event()

    def reply(number: int, body: dict) -> tuple[str, str]:
        if number > 1:
            release.wait(30)
        return "PASS: polite", "stop"

    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test")
    judge = OpenAIServer()
    judge.reply = reply
    (tmp_path / "live.yaml").write_text(
        "name: live-judge\n"
        "judge: {judge: polite, judge_model: nvidia_nim/judge, "
        f"judge_options: {{api_base: '{judge.url}'}}}}\n"
        "items:\n"
        "  - {id: a, output: Thanks, label: pass}\n"
        "  - {id: b, output: Hello, label: pass}\n"
    )
    try:
        with private_server(tmp_path) as url:
            page.add_init_script("localStorage.setItem('binex.tour.v1.done', '1')")
            page.goto(f"{url}/eval?tab=calibration")
            page.get_by_role("button", name="New calibration").click()
            page.get_by_label("Calibration file").select_option("live.yaml")
            form = page.get_by_role("region", name="New calibration")
            expect(form).to_contain_text("2 judge calls on nvidia_nim/judge")
            assert judge.bodies == []
            form.get_by_role("button", name="Start and pay").click()

            running = page.get_by_role("region", name="Calibration live-judge")
            expect(running).to_contain_text("1 of 2 judged")
            page.reload()
            expect(running).to_contain_text("1 of 2 judged")
            release.set()
            expect(running).to_be_hidden()
            expect(page.get_by_text("Coverage: 2 of 2 decided")).to_be_visible()
    finally:
        release.set()
        judge.close()
