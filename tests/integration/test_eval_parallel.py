"""`binex eval run --parallel` in an empty directory, as in CI (#213)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

WORKFLOW = """\
name: w
nodes:
  a:
    agent: "local://echo"
    inputs: {topic: "${user.topic}"}
    outputs: [out]
"""


def _eval(tmp_path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "binex", "eval", "run", "suite.yaml", *args],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
        env={**os.environ, "BINEX_STORE_PATH": str(tmp_path / "store")},
    )


def _suite(tmp_path, workflow: str) -> None:
    (tmp_path / "workflow.yaml").write_text(workflow)
    cases = "".join(f"  - {{id: c{i}, inputs: {{topic: t{i}}}}}\n" for i in range(8))
    (tmp_path / "suite.yaml").write_text(f"name: s\nworkflow: workflow.yaml\ncases:\n{cases}")


def test_parallel_cases_run_on_a_new_database(tmp_path):
    _suite(tmp_path, WORKFLOW)
    done = _eval(tmp_path, "--parallel", "8", "--json")
    assert done.returncode == 0, done.stdout + done.stderr
    cases = json.loads(done.stdout[done.stdout.index("{"):])["cases"]
    assert [(c["verdict"], c["error"]) for c in cases] == [("no_baseline", None)] * 8
    assert len({c["run_id"] for c in cases}) == 8


def test_the_table_says_why_a_case_failed(tmp_path):
    _suite(tmp_path, WORKFLOW.replace("local://echo", "nope://x"))
    done = _eval(tmp_path, "--parallel", "2")
    assert done.returncode == 1
    reasons = [line for line in done.stdout.splitlines() if line.startswith("  c0: ")]
    assert len(reasons) == 1
    assert len(reasons[0]) > len("  c0: ")
