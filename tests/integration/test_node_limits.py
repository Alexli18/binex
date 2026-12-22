"""Which deadline and how many attempts a node gets, through the CLI (#217)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest

from binex.adapters.local import LocalPythonAdapter
from binex.runtime.orchestrator import Orchestrator
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.workflow_spec.loader import load_workflow_from_string

NODE = "name: w\nnodes:\n  a: {{agent: 'local://echo', outputs: [o]{node}}}\n{rest}"


# The first six rows passed before #217 as well: existing files keep their limits.
@pytest.mark.parametrize(("node", "rest", "deadline_ms", "attempts"), [
    ("", "", None, 1),
    ("", "defaults: {retry_policy: {max_retries: 3}}", 120000, 3),
    ("", "defaults: {deadline_ms: 5000}", 5000, 1),
    (", deadline_ms: 7000", "", 7000, 1),
    (", deadline_ms: 7000", "defaults: {deadline_ms: 5000}", 7000, 1),
    (", retry_policy: {max_retries: 2}", "defaults: {retry_policy: {max_retries: 3}}", 120000, 2),
    ("", "defaults: {deadline_ms: null, retry_policy: {max_retries: 3}}", None, 3),
])
async def test_limits_of_a_node(node, rest, deadline_ms, attempts):
    seen = []

    async def handler(task, inputs):
        seen.append(task)
        return []

    orch = Orchestrator(InMemoryArtifactStore(), InMemoryExecutionStore())
    orch.dispatcher.register_adapter("local://echo", LocalPythonAdapter(handler=handler))
    await orch.run_workflow(load_workflow_from_string(NODE.format(node=node, rest=rest)))
    (task,) = seen
    assert task.deadline_ms == deadline_ms
    assert (task.retry_policy.max_retries if task.retry_policy else 1) == attempts


def _binex(tmp_path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "binex", *args], cwd=tmp_path, capture_output=True,
        text=True, timeout=60,
        env={**os.environ, "BINEX_STORE_PATH": str(tmp_path / "store"), **env},
    )


ADAPTER = """\
import asyncio
from binex.adapters.base import AgentHealth


class Slow:
    def create_adapter(self, uri, config):
        return self

    async def execute(self, task, input_artifacts, trace_id):
        {body}

    async def cancel(self, task_id):
        pass

    async def health(self):
        return AgentHealth.ALIVE
"""


def _slow(tmp_path, body: str, rest: str, node: str = "") -> None:
    (tmp_path / "slow_adapter.py").write_text(ADAPTER.format(body=body))
    (tmp_path / "w.yaml").write_text(
        "name: w\nnodes:\n  a:\n    agent: 'slow://x'\n    outputs: [o]\n"
        f"    config: {{adapter_class: slow_adapter.Slow}}\n{node}{rest}\n"
    )


@pytest.mark.parametrize(("rest", "node", "source"), [
    ("defaults: {deadline_ms: 200}", "", "defaults.deadline_ms"),
    ("", "    deadline_ms: 200\n", "the node's deadline_ms"),
])
def test_a_stopped_node_says_which_limit_stopped_it(tmp_path, rest, node, source):
    _slow(tmp_path, "await asyncio.sleep(30)", rest, node)
    done = _binex(tmp_path, "run", "w.yaml", PYTHONPATH=str(tmp_path))
    assert done.returncode == 1
    assert f"deadline exceeded: timed out after 0.2 s ({source})" in done.stderr

    run_id = re.search(r"run_[0-9a-f]+", done.stdout + done.stderr).group()
    assert '"timeout"' in _binex(tmp_path, "diagnose", run_id, "--json").stdout


def test_a_timeout_inside_the_adapter_keeps_its_own_text(tmp_path):
    _slow(tmp_path, "raise TimeoutError('upstream is slow')", "defaults: {deadline_ms: 9000}")
    done = _binex(tmp_path, "run", "w.yaml", PYTHONPATH=str(tmp_path))
    assert "upstream is slow" in done.stderr
    assert "deadline exceeded" not in done.stderr


@pytest.mark.parametrize("command", ["run", "validate"])
def test_warning_about_the_built_in_deadline(tmp_path, command):
    path = tmp_path / "w.yaml"
    text = "stopped after 120 s (1 of 1)"
    path.write_text(NODE.format(node="", rest="defaults: {retry_policy: {max_retries: 2}}"))
    warned = _binex(tmp_path, command, "w.yaml", "--json")
    if command == "run":  # validate --json prints no warnings at all
        assert text in warned.stderr
        json.loads(warned.stdout)  # stdout stays machine-readable
    assert text in _binex(tmp_path, command, "w.yaml").stderr

    for rest in ("", "defaults: {deadline_ms: 120000}", "defaults: {deadline_ms: null}"):
        path.write_text(NODE.format(node="", rest=rest))
        quiet = _binex(tmp_path, command, "w.yaml")
        assert quiet.returncode == 0
        assert "stopped after" not in quiet.stderr


def test_a_variable_without_effect_is_named_once(tmp_path):
    (tmp_path / "w.yaml").write_text(NODE.format(node="", rest=""))
    done = _binex(tmp_path, "run", "w.yaml", "--json", BINEX_DEFAULT_MAX_RETRIES="many")
    assert done.returncode == 0, done.stderr
    assert done.stderr.count("BINEX_DEFAULT_MAX_RETRIES has no effect") == 1
    json.loads(done.stdout)
    assert "has no effect" not in _binex(tmp_path, "run", "w.yaml").stderr
