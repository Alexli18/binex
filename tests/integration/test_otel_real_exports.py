"""Exports of real instrumentations (#269, #270).

The files were written by openinference-instrumentation-openai 0.1.81 and
opentelemetry-instrumentation-openai 0.64.2 and 0.40.7 around the same three calls
of a chat model: an answer, a tool call, an error.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.importers.otel import convert_trace
from tests.integration.test_collect_process import _collector

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otel"
EXPORTS = ["real-openinference", "real-openllmetry", "real-openllmetry-0.40"]


@pytest.fixture(autouse=True)
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    return tmp_path / "store"


def _import(path: Path) -> str:
    result = CliRunner().invoke(cli, ["import", "otel", str(path), "--json"])
    assert result.exit_code == 0, result.output
    return str(json.loads(result.stdout)["run_id"])


def _artifacts(store: Path) -> Iterator[tuple[str, str]]:
    for path in sorted(store.rglob("*_*put.json")):
        yield path.stem, json.dumps(json.loads(path.read_text())["content"])


@pytest.mark.parametrize("export", EXPORTS)
def test_messages_tokens_and_cost(store: Path, export: str) -> None:
    run_id = _import(FIXTURES / f"{export}.json")
    report = json.loads(CliRunner().invoke(cli, ["cost", "show", run_id, "--json"]).stdout)
    # Two calls with 1000 + 1000 tokens of gpt-4o; the third failed
    assert report["total_cost"] == pytest.approx(0.025)

    contents = dict(_artifacts(store))
    assert len(contents) == 5  # three prompts, two answers
    prompts = [c for name, c in contents.items() if name.endswith("_input")]
    answers = [c for name, c in contents.items() if name.endswith("_output")]
    assert sum("Be brief." in p and "What is 2+2?" in p for p in prompts) == 1
    assert sum("Four." in a for a in answers) == 1
    assert sum("weather" in a and "Oslo" in a for a in answers) == 1


def test_flattened_messages_become_messages(store: Path) -> None:
    _import(FIXTURES / "real-openinference.json")
    contents = {name: json.loads(c) for name, c in _artifacts(store)}
    assert contents["chatcompletion_input"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "What is 2+2?"},
    ]


def test_protobuf_client(store: Path) -> None:
    with _collector(store) as (process, client):
        response = client.post(
            "/v1/traces", content=(FIXTURES / "real-openinference.pb").read_bytes(),
            headers={"Content-Type": "application/x-protobuf"},
        )
        response.raise_for_status()
        process.terminate()
        process.wait(timeout=30)

    [span, *_] = json.loads((FIXTURES / "real-openinference.json").read_text())[
        "resourceSpans"][0]["scopeSpans"][0]["spans"]
    with sqlite3.connect(store / "binex.db") as db:
        [run] = db.execute("SELECT run_id, status, failed_nodes FROM runs").fetchall()
        failed = db.execute("SELECT error FROM execution_records WHERE status='failed'").fetchall()
    assert run == (f"otel-{span['traceId'][:12]}", "failed", 1)
    assert len(failed) == 1 and "bad request" in failed[0][0]


def _trace(trace_id: str, code: Any = 0, **attributes: str) -> list[dict[str, Any]]:
    return [{"scopeSpans": [{"spans": [{
        "traceId": trace_id, "spanId": "b" * 16, "name": "s",
        "startTimeUnixNano": "1", "endTimeUnixNano": "2", "status": {"code": code},
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
    }]}]}]


def test_status_by_name() -> None:
    assert convert_trace(_trace("a", "STATUS_CODE_ERROR")).run_summary.status == "failed"
    assert convert_trace(_trace("a", "STATUS_CODE_OK")).run_summary.status == "completed"


def test_id_that_is_not_a_file_name(store: Path) -> None:
    """A client with base64 ids got 200 and the trace was lost."""

    async def send() -> None:
        from binex.cli import get_stores
        from binex.importers.collector import create_collector_app

        execution, artifacts = get_stores()
        app = create_collector_app(execution, artifacts)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t",
            ) as client,
        ):
            payload = {"resourceSpans": _trace("a/b+c/def", **{"gen_ai.prompt": "hi"})}
            (await client.post("/v1/traces", json=payload)).raise_for_status()

    asyncio.run(send())
    with sqlite3.connect(store / "binex.db") as db:
        assert db.execute("SELECT run_id FROM runs").fetchall() == [("otel-a_b_c_def",)]
    assert [name for name, _ in _artifacts(store)] == ["s_input"]


def test_system_instructions_come_first() -> None:
    result = convert_trace(_trace("a", **{
        "gen_ai.system_instructions": '[{"type": "text", "content": "Be brief."}]',
        "gen_ai.input.messages": '[{"role": "user", "parts": []}]',
    }))
    assert [m["role"] for m in result.artifacts[0].content] == ["system", "user"]
