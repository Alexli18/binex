"""#152 end to end: `binex eval calibrate` with both judges.

The judges are Binex's own (node judge and suite llm_judge); only the model
call is stubbed, answering from the output text so the verdicts are known.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.stores.backends.sqlite import SqliteExecutionStore
from binex.ui.server import create_app

_real = litellm.acompletion

ITEMS = """\
items:
  - {id: good1, output: "Thank you, here is the answer.", label: pass}
  - {id: good2, output: "Happy to help: see below.", label: pass}
  - {id: rude1, output: "Figure it out yourself.", label: fail}
  - {id: rude2, output: "Thank you, figure it out.", label: fail}
  - {id: odd, output: "zzz", label: fail}
  - {id: held, output: "Thank you kindly.", label: pass, split: test}
"""


def _node_reply(text: str) -> str:
    if "zzz" in text:
        return "UNKNOWN: unreadable"
    return "PASS: polite" if "Thank you" in text or "Happy" in text else "FAIL: rude"


def _node_judge():
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        user = kwargs["messages"][1]["content"]
        return await _real(**kwargs, mock_response=_node_reply(user))

    return fake, calls


@pytest.fixture(autouse=True)
def _own_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Calibration reports are stored: not in the store of whoever runs the tests."""
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))


@pytest.fixture
def node_set(tmp_path: Path) -> Path:
    path = tmp_path / "polite.yaml"
    path.write_text(
        "name: polite-judge\n"
        "judge:\n  judge: \"The answer must be polite.\"\n  judge_model: gpt-4o-mini\n"
        + ITEMS
    )
    return path


def _invoke(*args: str, judge, input_text: str | None = None):
    try:
        runner = CliRunner(mix_stderr=False)
    except TypeError:
        runner = CliRunner()
    with patch("litellm.acompletion", judge):
        return runner.invoke(cli, ["eval", "calibrate", *args], input=input_text)


def test_estimate_is_shown_and_declining_calls_nothing(node_set: Path) -> None:
    judge, calls = _node_judge()
    result = _invoke(str(node_set), judge=judge, input_text="n\n")
    assert result.exit_code == 0
    assert "Calibration: 5 judge call(s) on 'gpt-4o-mini'" in result.stderr
    assert "estimated cost ~$" in result.stderr
    assert calls == []


def test_dev_split_metrics_json(node_set: Path) -> None:
    judge, calls = _node_judge()
    result = _invoke(str(node_set), "--yes", "--json", judge=judge)

    assert result.exit_code == 0, result.output
    assert len(calls) == 5  # dev only: the test item is not judged
    data = json.loads(result.stdout)
    assert data["split"] == "dev" and data["total"] == 5
    assert data["confusion"] == {"tp": 2, "fn": 0, "tn": 1, "fp": 1}
    assert data["tpr"] == 1.0 and data["tnr"] == pytest.approx(0.5)
    assert data["unknown"] == {"pass": 0, "fail": 1}
    assert [d["id"] for d in data["disagreements"]] == ["rude2"]
    assert data["disagreements"][0]["reason"] == "polite"
    assert data["spend"]["calls"] == 5 and data["spend"]["cost"] > 0
    assert "Judge spend: 5 calls" in result.stderr


def test_test_split_warns_against_tuning(node_set: Path) -> None:
    judge, calls = _node_judge()
    result = _invoke(str(node_set), "--split", "test", "--yes", judge=judge)
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    assert "do not tune the judge prompt on these results" in result.output


def test_text_report(node_set: Path) -> None:
    judge, _ = _node_judge()
    out = _invoke(str(node_set), "--yes", judge=judge).output
    assert "TPR (judge passes what humans pass): 100%" in out
    assert "TNR (judge fails what humans fail): 50%" in out
    assert "Coverage: 4/5 decided" in out
    assert "rude2" in out and "human fail, judge passed" in out
    assert "odd" in out and "unknown" in out


def test_suite_llm_judge_set(tmp_path: Path) -> None:
    path = tmp_path / "suite-judge.yaml"
    path.write_text(
        "name: cites\n"
        "judge: {type: llm_judge, prompt: \"Does it cite a source?\", model: gpt-4o-mini}\n"
        "items:\n"
        "  - {id: c1, output: \"see [1]\", label: pass}\n"
        "  - {id: c2, output: \"no refs\", label: fail}\n"
    )

    async def fake(**kwargs):
        user = kwargs["messages"][1]["content"]
        verdict = "pass" if "[1]" in user else "fail"
        content = json.dumps({"verdict": verdict, "reason": "r"})
        return await _real(**kwargs, mock_response=content)

    result = _invoke(str(path), "--yes", "--json", judge=fake)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["confusion"] == {"tp": 1, "fn": 0, "tn": 1, "fp": 0}
    assert data["judge_kind"] == "llm_judge"


@pytest.mark.parametrize("args, message", [
    (["--split", "test"], "no items in split 'test'"),
])
def test_empty_split_exits_2(tmp_path: Path, args, message) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("name: c\njudge: {judge: r}\nitems:\n  - {id: a, output: x, label: pass}\n")
    result = _invoke(str(path), *args, "--yes", judge=_node_judge()[0])
    assert result.exit_code == 2 and message in result.output


def test_invalid_file_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("name: c\njudge: {judge: r}\nitems: []\n")
    result = _invoke(str(path), "--yes", judge=_node_judge()[0])
    assert result.exit_code == 2 and "at least one item" in result.output


# -- saved reports (#180) ----------------------------------------------------

def _get(path: str) -> httpx.Response:
    async def get() -> httpx.Response:
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await client.get(f"/api/v1/eval/calibrations{path}")

    return asyncio.run(get())


def _saved() -> list[dict[str, Any]]:
    return _get("").json()["calibrations"]


def test_the_report_is_saved_with_the_judged_outputs(node_set: Path) -> None:
    judge, _ = _node_judge()
    result = _invoke(str(node_set), "--yes", "--json", judge=judge)
    printed = json.loads(result.stdout)

    [row] = _saved()
    assert f"Saved report {row['id']}" in result.stderr
    assert (row["name"], row["model"], row["split"], row["readable"]) == (
        "polite-judge", "gpt-4o-mini", "dev", True)
    assert "items" not in row
    saved = _get(f"/{row['id']}").json()
    assert {k: saved[k] for k in printed} == printed
    assert saved["rubric"] == "The answer must be polite." and saved["file_changed"] is False
    items = {i["id"]: i for i in saved["items"]}
    assert len(items) == 5
    assert items["rude2"] == {
        "id": "rude2", "split": "dev", "output": "Thank you, figure it out.",
        "label": "fail", "judge": "passed", "reason": "polite",
    }

    node_set.write_text(node_set.read_text() + "# edited\n")
    assert _get(f"/{row['id']}").json()["file_changed"] is True
    node_set.unlink()
    assert _get(f"/{row['id']}").json()["file_changed"] is None
    assert _get("/nope").status_code == 404


def test_no_save_and_declining_store_nothing(node_set: Path) -> None:
    judge, _ = _node_judge()
    result = _invoke(str(node_set), "--yes", "--no-save", judge=judge)
    assert "Agreement" in result.stdout and "Saved" not in result.stderr
    _invoke(str(node_set), judge=judge, input_text="n\n")
    assert _saved() == []


def test_a_failed_save_does_not_lose_the_paid_report(
    node_set: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*_: Any) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(SqliteExecutionStore, "save_calibration_report", broken)
    judge, _ = _node_judge()
    result = _invoke(str(node_set), "--yes", "--json", judge=judge)
    assert result.exit_code == 0
    assert json.loads(result.stdout)["total"] == 5
    assert "Warning: the report was not saved: disk full" in result.stderr


def test_a_damaged_report_does_not_hide_the_others(node_set: Path, tmp_path: Path) -> None:
    judge, _ = _node_judge()
    for _i in range(2):
        _invoke(str(node_set), "--yes", judge=judge)
    newest, _older = _saved()
    with sqlite3.connect(tmp_path / "store" / "binex.db") as con:
        con.execute("UPDATE calibration_reports SET report = '{' WHERE id = ?", (newest["id"],))
    assert [r["readable"] for r in _saved()] == [False, True]
    assert _get(f"/{newest['id']}").json()["error_code"] == "calibration_unreadable"
