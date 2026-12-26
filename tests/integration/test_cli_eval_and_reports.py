"""The CLI over real stores: eval, comparisons and reports (#261-#266, #275)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner, Result

from binex.cli import get_stores
from binex.cli.main import cli
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord
from binex.models.execution import ExecutionRecord, RunSummary
from binex.models.task import TaskStatus


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def binex(*args: str, code: int | None = 0) -> Result:
    result = CliRunner().invoke(cli, list(args))
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    if code is not None:
        assert result.exit_code == code, result.output
    return result


async def store_run(
    run_id: str, nodes: dict[str, Any], *, status: str = "completed",
    after: dict[str, list[str]] | None = None, **run: Any,
) -> None:
    """A finished run. A node whose value is an exception has failed."""
    exec_store, art_store = get_stores()
    await exec_store.create_run(RunSummary(
        run_id=run_id, workflow_name="w", status=status, total_nodes=len(nodes), **run))
    for name, value in nodes.items():
        failed = isinstance(value, Exception)
        if not failed:
            await art_store.store(Artifact(
                id=f"{run_id}_{name}", run_id=run_id, type="out", content=value,
                lineage=Lineage(produced_by=name)))
        await exec_store.record(ExecutionRecord(
            id=f"r_{run_id}_{name}", run_id=run_id, task_id=name, agent_id="local://x",
            status=TaskStatus.FAILED if failed else TaskStatus.COMPLETED,
            error=str(value) if failed else None, latency_ms=1, trace_id="t",
            input_artifact_refs=[f"{run_id}_{d}" for d in (after or {}).get(name, [])],
            output_artifact_refs=[] if failed else [f"{run_id}_{name}"]))
    await exec_store.close()


def workflow(path: Path, nodes: dict[str, Any], **fields: Any) -> str:
    path.write_text(yaml.safe_dump(
        {"name": "w", "nodes": {n: {"outputs": ["out"], **s} for n, s in nodes.items()},
         **fields}, sort_keys=False))
    return str(path)


def suite(path: Path, asserts: Any, flow: Any = "w.yaml") -> str:
    path.write_text(yaml.safe_dump(
        {"name": "s", "workflow": flow, "cases": [{"id": "one", "asserts": asserts}]}))
    return str(path)


# --- eval ------------------------------------------------------------------


async def assert_results(nodes: dict[str, Any], after: dict, asserts: list[dict]) -> list[str]:
    from binex.eval.models import EvalCase
    from binex.eval.suite_asserts import evaluate_asserts

    await store_run("r1", nodes, after=after)
    exec_store, art_store = get_stores()
    try:
        found = await evaluate_asserts(
            EvalCase(id="c", asserts=asserts), "r1", exec_store, art_store)
    finally:
        await exec_store.close()
    return [r.status for r in found]


async def test_asserts_without_a_node_check_the_last_one() -> None:
    assert await assert_results(
        {"draft": "TODO", "final": {"decision": "yes"}}, {"final": ["draft"]},
        [{"type": "contains", "value": "TODO"},
         {"type": "not_contains", "value": "TODO"},
         {"type": "json_path", "path": "$.decision"},
         {"type": "contains", "value": "TODO", "node": "draft"}],
    ) == ["failed", "passed", "passed", "passed"]


def test_the_last_node_of_a_suite_run(project: Path) -> None:
    """The whole way: the snapshot of the workflow says which node is the last."""
    workflow(project / "w.yaml", {
        "draft": {"agent": "local://echo"},
        "final": {"agent": "human://input", "depends_on": ["draft"]},
    })
    (project / "s.yaml").write_text(yaml.safe_dump({
        "name": "s", "workflow": "w.yaml", "cases": [{
            "id": "one", "inputs": {"final": "the end"}, "asserts": [
                {"type": "contains", "value": "the end"},
                {"type": "not_contains", "value": "no input"}]}]}))

    out = json.loads(binex("eval", "run", "s.yaml", "--json").stdout)

    assert [a["status"] for a in out["cases"][0]["assert_results"]] == ["passed", "passed"]


async def test_non_ascii_text_in_structured_output() -> None:
    assert await assert_results(
        {"a": {"city": "Москва"}}, {},
        [{"type": "contains", "value": "Москва"}, {"type": "not_contains", "value": "Москва"}],
    ) == ["passed", "failed"]


async def test_bless_finds_the_new_run_among_many(project: Path) -> None:
    exec_store, _ = get_stores()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(501):
        await exec_store.create_run(RunSummary(
            run_id=f"old{i}", workflow_name="w", status="completed", total_nodes=1,
            started_at=start + timedelta(minutes=i)))
    await exec_store.close()
    await store_run("new", {"a": "x"}, eval_suite_id="s", eval_case_id="one")
    workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    suite(project / "s.yaml", [])

    assert "Blessed one → new" in (await _in_thread("eval", "bless", "s.yaml")).output
    refused = await _in_thread("eval", "bless", "s.yaml", "--case", "typo", code=2)
    assert "no case 'typo'. Cases: one" in refused.output


async def _in_thread(*args: str, code: int | None = 0) -> Result:
    """Commands start their own event loop."""
    import asyncio

    return await asyncio.to_thread(binex, *args, code=code)


@pytest.mark.parametrize(("asserts", "flow", "message"), [
    (5, "w.yaml", "'asserts' of case 'one' must be a list"),
    ([], 5, "'workflow' must be the path"),
])
def test_malformed_suite(project: Path, asserts: Any, flow: Any, message: str) -> None:
    workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    assert message in binex("eval", "run", suite(project / "s.yaml", asserts, flow), code=2).output


def test_golden_setup_errors_are_not_regressions(project: Path) -> None:
    (project / "bad.yaml").write_text("nodes: [")
    good = workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})

    assert "Failed to parse YAML" in binex("eval", "golden", "bad.yaml", code=2).output
    assert "between 0.0 and 1.0" in binex(
        "eval", "golden", good, "--min-similarity", "1.5", code=2).output


def test_annotations_together_with_json(project: Path) -> None:
    workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    suite(project / "s.yaml", [{"type": "contains", "value": "never there"}])

    result = binex("eval", "run", "s.yaml", "--json", "--format", "github", code=1)

    assert json.loads(result.stdout)["failed"] == 1
    assert "::error file=s.yaml,title=one::" in result.stderr


# --- diff, bisect, diagnose --------------------------------------------------


@pytest.mark.parametrize(("good", "bad"), [
    (True, False), ("answer", ""), ([1], {}), ("answer", None), (0, 1),
])
async def test_output_that_became_empty_is_a_divergence(good: Any, bad: Any) -> None:
    await store_run("good", {"a": good})
    await store_run("bad", {"a": bad})

    report = json.loads((await _in_thread("bisect", "good", "bad", "--json")).stdout)

    assert report["divergence"]["node_id"] == "a"


async def test_similar_is_not_identical() -> None:
    text = "one two three four five six seven eight nine ten " * 10
    await store_run("good", {"a": text + "approved"})
    await store_run("bad", {"a": text + "Approved"})
    await store_run("same", {"a": text + "approved"})

    assert "within tolerance: a (similarity 0.99" in (
        await _in_thread("bisect", "good", "bad", "--no-rich")).output
    assert "identical" in (await _in_thread("bisect", "good", "same", "--no-rich")).output


async def test_similarity_of_long_texts() -> None:
    rows = [f"{i},{i * 7 % 100}\n" for i in range(200)]
    long = "line of words here. " * 2000
    await store_run("good", {"a": "".join(rows), "b": long + "approved"})
    await store_run("bad", {"a": "".join(rows[1:]), "b": long + "Approved"})

    steps = json.loads((await _in_thread("diff", "good", "bad", "--json")).stdout)["steps"]

    assert steps[0]["content_similarity"] > 0.99
    assert 0.999 < steps[1]["content_similarity"] < 1.0


async def test_one_letter_does_not_pass_as_identical() -> None:
    from binex.trace.diff import diff_runs

    long = "line of words here. " * 2000
    await store_run("good", {"a": long + "approved"})
    await store_run("bad", {"a": long + "Approved"})
    exec_store, art_store = get_stores()
    diff = await diff_runs(exec_store, art_store, "good", "bad")
    await exec_store.close()

    assert diff["summary"]["content_similarity"] < 1.0


async def test_only_descendants_are_affected() -> None:
    after = {"child": ["root"]}
    await store_run("good", {"root": "x", "child": "y", "zother": "first answer"}, after=after)
    await store_run(
        "bad", {"root": RuntimeError("401"), "zother": "9999"}, status="failed")

    report = json.loads((await _in_thread("bisect", "good", "bad", "--json")).stdout)

    assert report["divergence"]["node_id"] == "root"
    assert report["downstream_impact"] == ["child"]


async def test_diagnose_two_independent_failures() -> None:
    exec_store, _ = get_stores()
    nodes = {"a": {}, "b": {}, "after_a": {"depends_on": ["a"]}}
    snapshot = await exec_store.store_workflow_snapshot(yaml.safe_dump({"nodes": nodes}), 1)
    await exec_store.close()
    await store_run("r", {"a": RuntimeError("401"), "b": RuntimeError("no")},
                    status="failed", workflow_hash=snapshot)

    report = json.loads((await _in_thread("diagnose", "r", "--json")).stdout)

    assert report["root_cause"]["node_id"] == "a"
    assert report["affected_nodes"] == ["after_a"]


async def test_diagnose_a_run_over_its_budget() -> None:
    await store_run("r", {"a": "x"}, status="over_budget", total_cost=0.5, skipped_nodes=2)

    report = json.loads((await _in_thread("diagnose", "r", "--json")).stdout)

    assert report["status"] == "issues_found"
    assert "budget after $0.5000; 2 node(s) did not run" in report["recommendations"][0]


async def test_model_output_is_not_markup() -> None:
    await store_run("good", {"a": "plain", "b": "[bold]x[/bold]"})
    await store_run("bad", {"a": "See [/INST] end", "b": RuntimeError("bad [/x]")})

    for command in (["diff"], ["bisect"], ["bisect", "--diff"]):
        output = (await _in_thread(command[0], "good", "bad", *command[1:], "--rich")).output
        assert "[/INST]" in output, command
    for command in ("diagnose", "debug", "trace"):
        assert "[/x]" in (await _in_thread(command, "bad", "--rich")).output, command


# --- cached runs -------------------------------------------------------------


def test_a_cached_run_shows_its_output(project: Path) -> None:
    flow = workflow(project / "w.yaml", {
        "a": {"agent": "local://echo"}, "b": {"agent": "local://echo", "depends_on": ["a"]}})
    first = json.loads(binex("run", flow, "--cache", "--json").stdout)
    second = json.loads(binex("run", flow, "--cache", "--json").stdout)
    run_id = second["run_id"]

    assert first["output"] and second["output"] == first["output"]
    nodes = json.loads(binex("debug", run_id, "--json").stdout)["nodes"]
    assert [(len(n["input_artifacts"]), len(n["output_artifacts"])) for n in nodes] == [
        (0, 1), (1, 1)]
    assert len(json.loads(binex("artifacts", "list", run_id, "--json").stdout)) == 2
    binex("export", run_id, "--include-artifacts", "--format", "json", "-o", "out")
    assert len(json.loads((project / "out/export.json").read_text())["artifacts"]) == 2


async def test_a_cached_run_in_the_web_ui_and_mcp(project: Path) -> None:
    import httpx

    from binex.mcp_server import tools
    from binex.ui.server import create_app

    flow = workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    await _in_thread("run", flow, "--cache", "--json")
    run_id = json.loads((await _in_thread("run", flow, "--cache", "--json")).stdout)["run_id"]

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        api = f"/api/v1/runs/{run_id}"
        assert len((await client.get(f"{api}/artifacts")).json()["artifacts"]) == 1
        assert len((await client.get(f"{api}/debug")).json()["nodes"][0]["artifacts"]) == 1
    exec_store, art_store = get_stores()
    node = await tools.debug_node(exec_store, art_store, run_id, "a")
    newest = await tools.list_runs(exec_store, art_store, limit=1)
    await exec_store.close()
    assert len(node["outputs"]) == 1
    assert [r["run_id"] for r in newest["runs"]] == [run_id]


# --- other commands ------------------------------------------------------------


@pytest.mark.parametrize("command", [["replay", "--from", "a"], ["resume", "--force"]])
def test_deleted_workflow_file(project: Path, command: list[str]) -> None:
    flow = workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    run_id = json.loads(binex("run", flow, "--json").stdout)["run_id"]
    Path(flow).unlink()

    result = binex(command[0], run_id, *command[1:], code=None)

    assert result.exit_code != 0
    assert "w.yaml' not found" in result.output


def test_history_skips_a_commit_with_broken_yaml(project: Path) -> None:
    repo = project / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    for step, text in enumerate(["ok", "nodes: [", "ok2"]):
        if text.startswith("ok"):
            workflow(repo / "w.yaml", {"a": {"agent": "local://echo"}}, description=text)
        else:
            (repo / "w.yaml").write_text(text)
        git("add", "w.yaml")
        git("commit", "-qm", str(step))

    out = json.loads(binex("bisect", "history", "-w", str(repo / "w.yaml"), "--good", "HEAD~2",
                           "--bad", "HEAD", "--json", code=1).stdout)

    assert sorted(p["verdict"] for p in out["probes"]) == ["good", "skip"]


async def test_debug_filters_with_json() -> None:
    await store_run("r", {"a": "x", "b": RuntimeError("no")}, status="failed")

    def names(result: Result) -> list[str]:
        return [n["node_id"] for n in json.loads(result.stdout)["nodes"]]

    assert names(await _in_thread("debug", "r", "--json", "--errors")) == ["b"]
    assert names(await _in_thread("debug", "r", "--json", "--node", "a")) == ["a"]
    assert "no node 'typo'" in (await _in_thread("debug", "r", "--node", "typo", code=1)).output


async def test_export_refuses_contradictions() -> None:
    await store_run("r", {"a": "x"})
    await _in_thread("export", "r", "--last", "3", code=2)
    await _in_thread("export", "--last", "-1", code=2)


async def test_cost_simulate_of_the_last_node_and_the_judge() -> None:
    exec_store, _ = get_stores()
    snapshot = await exec_store.store_workflow_snapshot(yaml.safe_dump({
        "name": "w", "nodes": {"a": {"agent": "llm://gpt-4o", "outputs": ["o"]}}}), 1)
    for task, source in (("a", "llm_tokens"), ("a::judge", "judge")):
        await exec_store.record_cost(CostRecord(
            id=task, run_id="r", task_id=task, cost=1.0, source=source, model="gpt-4o",
            prompt_tokens=1000, completion_tokens=100))
    await exec_store.close()
    await store_run("r", {"a": "x"}, workflow_hash=snapshot)

    one = await _in_thread("cost", "simulate", "r", "--node", "a", "--model", "gpt-4o-mini")
    every = await _in_thread("cost", "simulate", "r", "--all-nodes", "gpt-4o-mini", "--json")

    assert "graph unavailable" not in one.output
    assert {n["node"]: n["affected"] for n in json.loads(every.stdout)["nodes"]} == {
        "a": "swapped", "a::judge": "unchanged"}


def test_live_table_run_uses_the_gateway(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from binex.cli import run as run_module

    flow = workflow(project / "w.yaml", {"a": {"agent": "local://echo"}})
    monkeypatch.setattr(run_module, "can_use_live", lambda: True)
    given: list[str | None] = []
    real = run_module.register_workflow_adapters

    def register(*args: Any, gateway_url: str | None = None, **kwargs: Any) -> None:
        given.append(gateway_url)
        real(*args, gateway_url=gateway_url, **kwargs)

    monkeypatch.setattr(run_module, "register_workflow_adapters", register)

    binex("run", flow, "-v", "--gateway", "http://127.0.0.1:1")

    assert given == ["http://127.0.0.1:1"]
