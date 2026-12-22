"""#150: nodes that are ready together stay within the budget together.

Through `binex run` and real HTTP; gpt-4o-mini has a price in LiteLLM, and the
server reports the token usage, so estimates and costs are the real ones.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from tests.integration.openai_server import OpenAIServer


class Server(OpenAIServer):
    """Counts how many requests are open at the same time."""

    def __init__(self) -> None:
        super().__init__()
        self.open = self.most_open = 0
        self.steps: list[str] = []
        self.count = threading.Lock()
        handler = self._http.RequestHandlerClass
        answer = handler.do_POST

        def do_post(request) -> None:
            with self.count:
                self.open += 1
                self.most_open = max(self.most_open, self.open)
            time.sleep(0.3)  # long enough for all concurrent requests to meet
            with self.count:
                self.open -= 1
            answer(request)

        handler.do_POST = do_post


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Server]:
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    srv = Server()
    monkeypatch.setenv("OPENAI_API_BASE", srv.url)
    try:
        yield srv
    finally:
        srv.close()


def _run(tmp_path: Path, budget: str, node: str, *extra: str, count: int = 4) -> str:
    wf = tmp_path / "flow.yaml"
    agent = "" if "agent:" in node else "agent: 'llm://openai/gpt-4o-mini', "
    wf.write_text(f"name: w\nbudget: {{{budget}}}\nnodes:\n" + "".join(
        f"  n{i}: {{{agent}system_prompt: n{i}, outputs: [o], {node}}}\n" for i in range(count)
    ) + "".join(extra))
    result = CliRunner().invoke(cli, ["run", str(wf)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.output


@pytest.mark.parametrize(("limit", "together"), [
    ("0.10", 4),   # all estimates of $0.02 fit
    ("0.05", 2),
    ("0.001", 1),  # none fits, but an estimate never stops a run
])
def test_as_many_nodes_start_as_fit(
    server: Server, tmp_path: Path, limit: str, together: int,
) -> None:
    out = _run(tmp_path, f"max_cost: {limit}, policy: stop", "cost: {estimate: 0.02}")
    assert server.most_open == together
    assert "Status: completed" in out and len(server.bodies) == 4  # they waited, none skipped


def test_overspending_stops_after_one_node_instead_of_all(
    server: Server, tmp_path: Path,
) -> None:
    """Every call really costs more than the whole budget."""
    out = _run(tmp_path, "max_cost: 0.000001, policy: stop", "config: {max_tokens: 100}")
    assert len(server.bodies) == 1  # was 4
    assert "over_budget" in out


def test_llm_nodes_are_estimated_from_max_tokens(server: Server, tmp_path: Path) -> None:
    # gpt-4o-mini: $0.60 per million completion tokens, so 1000 are $0.0006
    _run(tmp_path, "max_cost: 0.0015, policy: stop", "config: {max_tokens: 1000}")
    assert server.most_open == 2


@pytest.mark.parametrize("budget", ["max_cost: 0.001, policy: warn", "max_cost: 0.001"])
def test_policy_warn_does_not_slow_the_run(
    server: Server, tmp_path: Path, budget: str,
) -> None:
    _run(tmp_path, budget, "cost: {estimate: 0.02}")
    assert server.most_open == 4


def test_unknown_price_starts_at_once_with_a_warning(
    server: Server, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    _run(tmp_path, "max_cost: 0.001, policy: stop", "agent: 'llm://openai/my-own-model'")
    assert server.most_open == 4
    warnings = [r for r in caplog.records if "not known in advance" in r.message]
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING


def test_node_budget_is_the_estimate_when_there_is_no_price(
    server: Server, tmp_path: Path,
) -> None:
    _run(tmp_path, "max_cost: 0.05, policy: stop",
         "agent: 'llm://openai/my-own-model', budget: 0.02")
    assert server.most_open == 2


def test_dependents_of_waiting_and_skipped_nodes_still_run(
    server: Server, tmp_path: Path,
) -> None:
    server.reply = lambda n, body: ("no", "stop")
    out = _run(
        tmp_path, "max_cost: 0.03, policy: stop", "cost: {estimate: 0.02}",
        "  extra: {agent: 'llm://openai/gpt-4o-mini', outputs: [o], depends_on: [n0],"
        " when: '${n0.o} == yes', system_prompt: extra}\n",
        "  end: {agent: 'llm://openai/gpt-4o-mini', outputs: [o], system_prompt: end,"
        " cost: {estimate: 0.02}, depends_on: [n0, n1, n2, n3, extra]}\n",
    )
    assert server.most_open == 1, out
    prompts = [b["messages"][0]["content"] for b in server.bodies]
    assert prompts == ["n0", "n1", "n2", "n3", "end"]


def test_rounds_of_a_pattern_run_under_a_tight_budget(server: Server, tmp_path: Path) -> None:
    out = _run(tmp_path, "max_cost: 0.03, policy: stop",
               "pattern: debate, config: {rounds: 2, max_tokens: 40000}", count=1)
    assert "Status: completed" in out and len(server.bodies) == 8
    assert server.most_open == 1
