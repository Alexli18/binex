"""Cost of imported OTel traces (#228): real CLI, SQLite and files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import litellm
import pytest
from click.testing import CliRunner

from binex.cli.main import cli

MODEL = "gpt-4o-mini"
TOKENS = {
    "gen_ai.request.model": MODEL,
    "gen_ai.usage.prompt_tokens": 1000,
    "gen_ai.usage.completion_tokens": 1000,
}


def _value(value: Any) -> dict[str, Any]:
    kind = {str: "stringValue", int: "intValue", float: "doubleValue"}[type(value)]
    return {kind: value}


def _import(tmp_path: Path, attributes: dict[str, Any]) -> dict[str, Any]:
    """Import a trace with one LLM span; returns the cost report of its run."""
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": "a" * 32, "spanId": "b" * 16, "name": "llm",
        "startTimeUnixNano": "1000000000", "endTimeUnixNano": "2000000000",
        "attributes": [{"key": k, "value": _value(v)} for k, v in attributes.items()],
    }]}]}]}))
    imported = CliRunner().invoke(cli, ["import", "otel", str(trace), "--json"])
    assert imported.exit_code == 0, imported.output
    run_id = json.loads(imported.stdout)["run_id"]
    shown = CliRunner().invoke(cli, ["cost", "show", run_id, "--json"])
    assert shown.exit_code == 0, shown.output
    report: dict[str, Any] = json.loads(shown.stdout)
    return report


@pytest.fixture(autouse=True)
def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))


@pytest.mark.parametrize("attributes", [
    {**TOKENS, "gen_ai.usage.total_cost": 0.25},
    {"llm.input_messages": "hi", "llm.model_name": MODEL, "llm.token_count.total_cost": 0.25},
])
def test_cost_given_by_the_span(tmp_path: Path, attributes: dict[str, Any]) -> None:
    report = _import(tmp_path, attributes)
    assert report["total_cost"] == 0.25
    assert [n["source"] for n in report["nodes"]] == ["agent_report"]


def test_cost_computed_from_tokens(tmp_path: Path) -> None:
    report = _import(tmp_path, TOKENS)
    expected = sum(litellm.cost_per_token(
        model=MODEL, prompt_tokens=1000, completion_tokens=1000,
    ))
    assert expected > 0
    assert report["total_cost"] == pytest.approx(expected)
    assert [n["source"] for n in report["nodes"]] == ["llm_tokens"]


def test_model_without_a_known_price(tmp_path: Path) -> None:
    report = _import(tmp_path, {**TOKENS, "gen_ai.request.model": "no-such-model"})
    assert report["total_cost"] == 0
    assert [n["source"] for n in report["nodes"]] == ["llm_tokens_unavailable"]
