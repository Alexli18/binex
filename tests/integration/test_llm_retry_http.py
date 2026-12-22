"""#172 through `binex run` and real HTTP: one retry level for llm:// nodes."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.adapters.llm import MAX_RETRIES, LLMAdapter
from binex.cli.main import cli
from tests.integration.openai_server import OpenAIServer


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[OpenAIServer]:
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    srv = OpenAIServer()
    try:
        yield srv
    finally:
        srv.close()


def _run(tmp_path: Path, url: str, model: str):
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        f"name: w\nnodes:\n  n1:\n    agent: llm://{model}\n    system_prompt: hi\n"
        f"    outputs: [result]\n    config: {{api_base: '{url}'}}\n"
    )
    return CliRunner().invoke(cli, ["run", str(wf)])


# nvidia_nim is the provider for which LiteLLM ignores a plain max_retries=0.
models = pytest.mark.parametrize("model", ["openai/m", "nvidia_nim/m"])


@models
def test_attempts_are_the_real_number_of_requests(
    server: OpenAIServer, tmp_path: Path, model: str,
) -> None:
    server.reply = lambda n, body: 429
    result = _run(tmp_path, server.url, model)
    assert result.exit_code != 0, result.output
    assert len(server.bodies) == MAX_RETRIES  # was 9
    assert "max_retries" not in server.bodies[0]


@models
def test_node_recovers_from_a_transient_failure(
    server: OpenAIServer, tmp_path: Path, model: str,
) -> None:
    server.reply = lambda n, body: 503 if n < MAX_RETRIES else ("done", "stop")
    result = _run(tmp_path, server.url, model)
    assert result.exit_code == 0, result.output
    assert len(server.bodies) == MAX_RETRIES


async def test_failed_stream_is_one_request(server: OpenAIServer) -> None:
    server.reply = lambda n, body: 429
    adapter = LLMAdapter(model="nvidia_nim/m", api_base=server.url)
    kwargs = adapter._build_completion_kwargs([{"role": "user", "content": "x"}])
    with pytest.raises(Exception, match="slow down"):
        await adapter._streaming_completion(kwargs)
    assert len(server.bodies) == 1  # was 3, before the non-streaming fallback


def test_retry_log_matches_the_requests(
    server: OpenAIServer, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    server.reply = lambda n, body: 429 if n == 1 else ("done", "stop")
    with caplog.at_level(logging.WARNING, logger="binex.llm_retry"):
        assert _run(tmp_path, server.url, "openai/m").exit_code == 0
    assert len(server.bodies) == 2
    assert sum("attempt 1/3" in r.getMessage() for r in caplog.records) == 1
