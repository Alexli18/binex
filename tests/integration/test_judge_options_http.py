"""#171 through the public CLI and real HTTP: LiteLLM and its SDK client run for
real against a local OpenAI-compatible server. Nothing in Binex is stubbed."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from tests.integration.openai_server import OpenAIServer

RATE_LIMITED = 429


@pytest.fixture(autouse=True)
def _own_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Calibration reports are stored: not in the store of whoever runs the tests."""
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[OpenAIServer]:
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    srv = OpenAIServer()
    try:
        yield srv
    finally:
        srv.close()


# nvidia_nim is the provider for which LiteLLM ignores a plain max_retries=0.
def _calibrate(tmp_path: Path, judge: str, *, items: int = 1):
    path = tmp_path / "cal.yaml"
    rows = "".join(f"  - {{id: i{n}, output: thanks, label: pass}}\n" for n in range(items))
    path.write_text(f"name: c\njudge: {judge}\nitems:\n{rows}")
    result = CliRunner().invoke(cli, ["eval", "calibrate", str(path), "--yes", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout), result.stderr


def _node(url: str, extra: str = "") -> str:
    return (f"{{judge: polite, judge_model: nvidia_nim/judge, "
            f"judge_options: {{api_base: '{url}'{extra}}}}}")


def _suite(url: str, extra: str = "") -> str:
    return (f"{{type: llm_judge, prompt: polite, model: nvidia_nim/judge, "
            f"options: {{api_base: '{url}'{extra}}}}}")


def test_calibrate_retries_429_and_reports_it(server: OpenAIServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: RATE_LIMITED if n < 3 else ("PASS: ok", "stop")
    data, stderr = _calibrate(tmp_path, _node(server.url))
    assert data["confusion"]["tp"] == 1
    assert len(server.bodies) == 3
    assert data["spend"]["retries"] == 2 and data["spend"]["calls"] == 1
    assert "2 retried request(s)" in stderr


@pytest.mark.parametrize("judge", [_node, _suite])
def test_attempts_are_the_real_number_of_requests(
    server: OpenAIServer, tmp_path: Path, judge,
) -> None:
    server.reply = lambda n, body: RATE_LIMITED
    data, _ = _calibrate(tmp_path, judge(server.url, ", max_attempts: 2"))
    assert len(server.bodies) == 2  # not 6: the SDK client must not retry as well
    assert data["error"]["pass"] == 1
    assert "slow down" in data["undecided"][0]["reason"]


def test_options_are_in_the_request_body(server: OpenAIServer, tmp_path: Path) -> None:
    extra = ", max_tokens: 99, extra_body: {chat_template_kwargs: {enable_thinking: false}}"
    _calibrate(tmp_path, _node(server.url, extra))
    body = server.bodies[0]
    assert body["max_tokens"] == 99
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "max_retries" not in body


@pytest.mark.parametrize("judge, text", [
    (_node, "A PASS needs thanks, which are here.\nPASS: thanks"),
    (_suite, 'Thanks are here.\n{"reason": "thanks", "verdict": "pass"}'),
])
def test_reasoning_first_verdict(server: OpenAIServer, tmp_path: Path, judge, text: str) -> None:
    server.reply = lambda n, body: (text, "stop")
    data, _ = _calibrate(tmp_path, judge(server.url, ", verdict: last"))
    assert data["confusion"]["tp"] == 1


def test_rpm_spaces_real_requests(server: OpenAIServer, tmp_path: Path) -> None:
    import time

    started = time.monotonic()
    data, stderr = _calibrate(tmp_path, _node(server.url, ", rpm: 120"), items=4)
    assert data["decided"] == 4
    assert time.monotonic() - started >= 1.5  # 3 gaps of 0.5 s, although --parallel is 4
    assert "Rate limit: 120 requests/min" in stderr


def test_binex_run_truncated_judge_blocks_the_node(server: OpenAIServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: (None, "length")
    wf = tmp_path / "flow.yaml"
    wf.write_text(
        "name: judged\nnodes:\n  n1:\n    agent: local://echo\n    outputs: [result]\n"
        f"    assertions:\n      - {_node(server.url)}\n"
    )
    result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exit_code != 0, result.output
    db = next((tmp_path / "store").rglob("*.db"))
    con = sqlite3.connect(db)
    try:
        error, = con.execute("SELECT error FROM execution_records").fetchone()
        cost_rows, = con.execute(
            "SELECT count(*) FROM cost_records WHERE source='judge'"
        ).fetchone()
    finally:
        con.close()
    assert error.startswith("assertion error: ") and "empty_or_truncated_reply" in error
    assert cost_rows == 1  # billed, so recorded, although the reply was unusable


def test_eval_run_uses_the_options(server: OpenAIServer, tmp_path: Path) -> None:
    server.reply = lambda n, body: (
        RATE_LIMITED if n == 1 else ('{"reason": "ok", "verdict": "pass"}', "stop")
    )
    (tmp_path / "flow.yaml").write_text(
        "name: w\nnodes:\n  n1:\n    agent: local://echo\n    outputs: [result]\n"
    )
    suite = tmp_path / "suite.yaml"
    suite.write_text(
        "name: s\nworkflow: flow.yaml\ncases:\n  - id: c\n    asserts:\n"
        f"      - {_suite(server.url, ', verdict: last')}\n"
    )
    result = CliRunner().invoke(cli, ["eval", "run", str(suite), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["cases"][0]["assert_results"][0]["status"] == "passed"
    assert len(server.bodies) == 2


def test_mistyped_option_is_a_load_error(tmp_path: Path) -> None:
    path = tmp_path / "cal.yaml"
    path.write_text(f"name: c\njudge: {_node('http://x', ', max_token: 5')}\n"
                    "items:\n  - {id: a, output: x, label: pass}\n")
    result = CliRunner().invoke(cli, ["eval", "calibrate", str(path), "--yes"])
    assert result.exit_code == 2 and "max_token" in result.output


# -- temperature (#176) ------------------------------------------------------

@pytest.fixture
def openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("LITELLM_DROP_PARAMS", raising=False)


def _with_model(judge: str, model: str) -> str:
    return judge.replace("nvidia_nim/judge", model)


@pytest.mark.usefixtures("openai_key")
@pytest.mark.parametrize("judge, reply", [
    (_node, "PASS: ok"), (_suite, '{"reason": "ok", "verdict": "pass"}'),
])
@pytest.mark.parametrize("model, sent", [
    ("openai/gpt-4o-mini", True), ("openai/gpt-5-mini", False), ("openai/o3-mini", False),
])
def test_temperature_is_left_out_where_the_model_refuses_it(
    server: OpenAIServer, tmp_path: Path, judge, reply: str, model: str, sent: bool,
) -> None:
    server.reply = lambda n, body: (reply, "stop")
    data, _ = _calibrate(tmp_path, _with_model(judge(server.url), model))
    assert data["confusion"]["tp"] == 1, data["undecided"]
    [body] = server.bodies
    assert body.get("temperature", "absent") == (0 if sent else "absent")


def test_temperature_can_be_set_or_left_out(server: OpenAIServer, tmp_path: Path) -> None:
    _calibrate(tmp_path, _node(server.url, ", temperature: null"))
    _calibrate(tmp_path, _node(server.url, ", temperature: 0.7"))
    assert [b.get("temperature", "absent") for b in server.bodies] == ["absent", 0.7]


@pytest.mark.usefixtures("openai_key")
def test_a_chosen_temperature_is_not_dropped_silently(
    server: OpenAIServer, tmp_path: Path,
) -> None:
    judge = _with_model(_node(server.url, ", temperature: 0.7"), "openai/gpt-5-mini")
    data, _ = _calibrate(tmp_path, judge)
    assert data["error"]["pass"] == 1 and server.bodies == []
    assert "temperature" in data["undecided"][0]["reason"]


async def test_gemini_flash_lite_and_the_semantic_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model of the report; its parameters are checked before any request."""
    import litellm

    from binex.llm_retry import judge_completion
    from binex.trace.semantic_judge import make_semantic_judge

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("LITELLM_DROP_PARAMS", raising=False)
    model = "gemini/gemini-3.5-flash-lite"
    real, sent = litellm.acompletion, []

    async def recording(**kwargs):
        sent.append("temperature" in kwargs)
        # The mocked reply is used only once LiteLLM has accepted the parameters.
        return await real(**kwargs, mock_response='{"meaning": {"changed": false}}')

    monkeypatch.setattr(litellm, "acompletion", recording)
    await judge_completion(model=model, messages=[{"role": "user", "content": "x"}], temperature=0)
    assert await make_semantic_judge(model)("a", "b") != {}
    assert sent == [True, False, True, False]
