"""Patterns through `binex run` and real HTTP (#199, #204, #205), and the model
settings of nodes that share a model (#206)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from binex.cli.main import cli
from binex.patterns.models import VALID_PATTERNS
from tests.integration.openai_server import OpenAIServer


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[OpenAIServer]:
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    srv = OpenAIServer()
    monkeypatch.setenv("OPENAI_API_BASE", srv.url)
    try:
        yield srv
    finally:
        srv.close()


class Flow:
    """A workflow with one pattern node ``p``. The model answers ``<step> <n>``,
    or what ``replies`` says for that call."""

    def __init__(self, server: OpenAIServer, tmp_path: Path) -> None:
        self.server, self.tmp_path = server, tmp_path
        self.calls: Counter[str] = Counter()
        self.replies: dict[str, Callable[[int], str]] = {}
        server.reply = self._reply

    def _reply(self, n: int, body: dict) -> tuple[str, str]:
        step = re.search(r"STEP=(\w+)", body["messages"][0]["content"])[1]
        self.calls[step] += 1
        reply = self.replies.get(step, lambda n: f"{step} {n}")
        return reply(self.calls[step]), "stop"

    def run(self, pattern: str, steps: list[str], config: str = "", node: str = "",
            rest: str = "", before: str = "", exit_code: int = 0) -> str:
        prompts = ", ".join(f"{s}: {{prompt: 'STEP={s}'}}" for s in steps)
        wf = self.tmp_path / "flow.yaml"
        wf.write_text(
            f"name: w\nnodes:\n{before}  p:\n    agent: llm://openai/m\n    pattern: {pattern}\n"
            f"    outputs: [result]\n{node}"
            f"    config: {{{config} steps: {{{prompts}}}}}\n{rest}"
        )
        # `input` answers no question: a prompt on the terminal would abort the run
        result = CliRunner().invoke(cli, ["run", str(wf)], input="")
        assert result.exit_code == exit_code, result.output
        return result.output

    def user_messages(self, step: str) -> list[str]:
        return [b["messages"][-1]["content"] for b in self.server.bodies
                if f"STEP={step}" in b["messages"][0]["content"]]

    def records(self) -> list[tuple[str, str]]:
        with sqlite3.connect(self.tmp_path / "store" / "binex.db") as db:
            return db.execute("SELECT task_id, status FROM execution_records").fetchall()

    def assertions(self) -> list[list | None]:
        with sqlite3.connect(self.tmp_path / "store" / "binex.db") as db:
            rows = db.execute("SELECT assertions FROM execution_records").fetchall()
        return [json.loads(r[0]) if r[0] else None for r in rows]


@pytest.fixture
def flow(server: OpenAIServer, tmp_path: Path) -> Flow:
    return Flow(server, tmp_path)


STEPS = {
    "critic": ["draft", "critique", "refine"],
    "debate": ["agent", "collector", "judge"],
    "best_of_n": ["variant", "judge"],
    "reflexion": ["actor", "reflector"],
    "scatter": ["mapper", "worker", "reducer"],
    "fsm": ["start", "end"],
    "constitutional": ["generate", "critique_principles", "revise"],
    "chain_of_verification": ["generate", "extract_claims", "verify_each", "revise"],
    "plan_execute": ["planner", "executor", "verifier"],
}
AFTER = """  after:
    agent: llm://openai/m
    system_prompt: STEP=after
    inputs: {text: "${p.result}"}
    outputs: [o]
    depends_on: [p]
"""


@pytest.mark.parametrize("pattern", sorted(VALID_PATTERNS))
def test_every_call_of_every_pattern_is_recorded(flow: Flow, pattern: str) -> None:
    output = flow.run(pattern, STEPS[pattern], config="max_workers: 2,", rest=AFTER)
    assert "crashed" not in output and "Traceback" not in output
    records = flow.records()
    assert {status for _, status in records} == {"completed"}
    assert len(records) == len(flow.server.bodies)
    assert set(flow.calls) == {*STEPS[pattern], "after"}


@pytest.mark.parametrize(("pattern", "review"), [
    ("reflexion", "reflector"), ("plan_execute", "verifier"),
])
def test_repeats_until_done(flow: Flow, pattern: str, review: str) -> None:
    first, result = STEPS[pattern][0], STEPS[pattern][-2]
    flow.replies[review] = lambda n: "not DONE yet: be shorter" if n == 1 else "**DONE**."
    flow.run(pattern, STEPS[pattern], rest=AFTER)
    assert flow.calls[first] == flow.calls[review] == 2
    before, again = flow.user_messages(first)
    assert "be shorter" not in before
    assert "be shorter" in again and f"{result} 1" in again
    # The next node gets the work, not the word DONE
    [text] = flow.user_messages("after")
    assert f"{result} 2" in text and "DONE" not in text


def test_stops_at_the_limit_with_the_last_result(flow: Flow) -> None:
    flow.run("reflexion", STEPS["reflexion"], rest=AFTER)
    assert flow.calls["actor"] == flow.calls["reflector"] == 3
    assert "actor 3" in flow.user_messages("after")[0]


@pytest.mark.parametrize("rounds", [1, 2, 3])
def test_critic_runs_exactly_that_many_rounds(flow: Flow, rounds: int) -> None:
    flow.run("critic", STEPS["critic"], config=f"rounds: {rounds},")
    assert set(flow.calls.values()) == {rounds}
    assert [f"refine {n}" in m for n, m in enumerate(flow.user_messages("draft"))] == (
        [False] + [True] * (rounds - 1))


def test_all_debaters_take_part_in_every_round(flow: Flow) -> None:
    flow.run("debate", ["agent_1", "agent_2", "collector", "judge"], config="rounds: 2,")
    assert set(flow.calls.values()) == {2}
    for agent in ("agent_1", "agent_2"):
        assert "judge 1" in flow.user_messages(agent)[1]


def test_an_outer_loop_starts_the_rounds_again(flow: Flow) -> None:
    flow.replies["check"] = lambda n: "again" if n == 1 else "fine"
    flow.run("critic", STEPS["critic"], config="rounds: 2,", rest="""  check:
    agent: llm://openai/m
    system_prompt: STEP=check
    outputs: [o]
    depends_on: [p]
    back_edge: {target: p.draft, when: "${check.o} == again", max_iterations: 2}
""")
    assert flow.calls == {"draft": 4, "critique": 4, "refine": 4, "check": 2}


@pytest.mark.parametrize(("answer", "ran"), [("yes", True), ("no", False)])
def test_condition_skips_the_whole_pattern(flow: Flow, answer: str, ran: bool) -> None:
    flow.replies["gate"] = lambda n: answer
    flow.run(
        "critic", STEPS["critic"],
        before="  gate: {agent: 'llm://openai/m', system_prompt: STEP=gate, outputs: [o]}\n",
        node="    depends_on: [gate]\n    when: '${gate.o} == yes'\n",
    )
    assert set(flow.calls) == ({"gate", *STEPS["critic"]} if ran else {"gate"})


def test_assertions_check_the_result_once(flow: Flow) -> None:
    flow.run("reflexion", STEPS["reflexion"],
             node="    assertions: [{contains: 'actor 3'}]\n")
    checked = [a for a in flow.assertions() if a is not None]
    assert len(checked) == 1 and checked[0][0]["status"] == "passed"


def test_cache_repeats_the_whole_loop_for_free(flow: Flow) -> None:
    for _ in range(2):
        flow.replies["reflector"] = lambda n: "DONE" if n == 2 else "shorter"
        flow.run("reflexion", STEPS["reflexion"], node="    cache: true\n")
        assert flow.calls == {"actor": 2, "reflector": 2}
    assert len(flow.records()) == 8


def test_unsupported_field_is_a_clear_error(flow: Flow) -> None:
    output = flow.run("critic", [], node="    workspace: write\n", exit_code=2)
    assert "a pattern node does not support: workspace" in output
    assert "Traceback" not in output and not flow.server.bodies


def test_model_settings_reach_the_model(flow: Flow) -> None:
    flow.run("critic", STEPS["critic"], config="temperature: 0.3,")
    assert [b["temperature"] for b in flow.server.bodies] == [0.3] * 3


def test_nodes_with_one_model_keep_their_own_settings(
    server: OpenAIServer, tmp_path: Path,
) -> None:
    other = OpenAIServer()
    try:
        wf = tmp_path / "flow.yaml"
        wf.write_text(f"""name: w
nodes:
  a: {{agent: "llm://openai/m", outputs: [o], config: {{temperature: 0.1}}}}
  b: {{agent: "llm://openai/m", outputs: [o], depends_on: [a],
       config: {{api_base: "{other.url}", temperature: 0.9, max_tokens: 50}}}}
""")
        result = CliRunner().invoke(cli, ["run", str(wf)])
        assert result.exit_code == 0, result.output
        [a], [b] = server.bodies, other.bodies
        assert (a["temperature"], a.get("max_tokens")) == (0.1, None)
        assert (b["temperature"], b["max_tokens"]) == (0.9, 50)
    finally:
        other.close()


def test_hand_written_back_edge_may_be_unconditional(flow: Flow) -> None:
    flow.run("fsm", ["start", "end"], rest="""  b: {agent: 'llm://openai/m', outputs: [o],
      depends_on: [p],
      system_prompt: STEP=b, back_edge: {target: b, when: "false"}}
""")
    assert flow.calls["b"] == 1


@pytest.mark.parametrize("command", ["run", "freeze", "validate"])
def test_workflow_that_does_not_load_is_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str,
) -> None:
    monkeypatch.chdir(tmp_path)  # `freeze` writes its lockfile there
    wf = tmp_path / "flow.yaml"
    wf.write_text("name: w\nnodes:\n  a: {agent: 'llm://m', outputs: [o], "
                  "pattern: critic, foreach: b}\n")
    result = CliRunner().invoke(cli, [command, str(wf)])
    assert result.exit_code in (1, 2) and isinstance(result.exception, SystemExit)
    assert "a pattern node does not support: foreach" in result.output


@pytest.mark.parametrize(("pattern", "step", "sources"), [
    ("critic", "refine", ["draft", "critique"]),
    ("constitutional", "revise", ["generate", "critique_principles"]),
    ("chain_of_verification", "revise", ["generate", "verify_each"]),
    ("plan_execute", "verifier", ["planner", "executor"]),
])
def test_step_gets_the_material_it_works_on(
    flow: Flow, pattern: str, step: str, sources: list[str],
) -> None:
    flow.run(pattern, STEPS[pattern], config="max_iterations: 1,")
    [message] = flow.user_messages(step)
    assert re.findall(r"Input \((\w+)\):\n(\w+) 1", message) == [(s, s) for s in sources]


@pytest.mark.parametrize(("pattern", "step", "count"), [
    ("debate", "agent", 2), ("best_of_n", "variant", 3),
])
def test_every_parallel_step_gets_the_inputs(
    flow: Flow, pattern: str, step: str, count: int,
) -> None:
    flow.run(pattern, STEPS[pattern], node="    inputs: {topic: tea or coffee}\n")
    messages = flow.user_messages(step)
    assert len(messages) == count and all("topic: tea or coffee" in m for m in messages)


def test_every_scatter_worker_has_its_own_number(flow: Flow) -> None:
    flow.run("scatter", STEPS["scatter"], config="max_workers: 3,")
    prompts = [b["messages"][0]["content"] for b in flow.server.bodies]
    assert "at most 3" in prompts[0]
    numbers = sorted(re.search(r"sub-task number (\d)", p)[1] for p in prompts[1:4])
    assert numbers == ["1", "2", "3"]
    assert "NO SUB-TASK" in prompts[4]


def test_input_order_does_not_change_between_processes(
    server: OpenAIServer, tmp_path: Path,
) -> None:
    """A random order also made the cache miss (#209)."""
    server.reply = lambda n, body: (body["messages"][0]["content"], "stop")
    sources = ["cc", "aa", "bb"]
    wf = tmp_path / "flow.yaml"
    node = "  {}: {{agent: 'llm://openai/m', system_prompt: {}, outputs: [o], cache: true{}}}\n"
    wf.write_text("name: w\nnodes:\n" + "".join(node.format(s, s, "") for s in sources)
                  + node.format("z", "z", f", depends_on: [{', '.join(sources)}]"))
    for seed in ("0", "2", "3"):
        subprocess.run(
            [sys.executable, "-c", "from binex.cli.main import main; main()", "run", str(wf)],
            env={**os.environ, "PYTHONHASHSEED": seed}, cwd=tmp_path, check=True,
            capture_output=True, timeout=60,
        )
    assert len(server.bodies) == 4  # everything after the first run came from the cache
    [z] = [b for b in server.bodies if b["messages"][0]["content"] == "z"]
    assert re.findall(r"\n(\w\w)$", z["messages"][1]["content"], re.M) == sources
