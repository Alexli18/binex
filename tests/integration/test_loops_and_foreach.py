"""foreach with the other features of a node, and nodes next to a loop (#259, #273, #276)."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from binex.adapters.base import ExecutionResult
from binex.adapters.local import LocalPythonAdapter
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord
from binex.models.execution import RunSummary
from binex.models.task import TaskNode
from binex.models.workflow import WorkflowSpec
from binex.runtime.orchestrator import Orchestrator
from binex.runtime.resume import ResumeEngine
from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.workflow_spec.validator import validate_workflow


class Script:
    """Every node answers with the next of its *replies*; the last one repeats."""

    def __init__(self, nodes: dict[str, dict[str, Any]], **workflow: Any) -> None:
        self.spec = WorkflowSpec(
            name="w", source_path="w.yaml",
            nodes={n: {"agent": "local://node", "outputs": ["out"], **s}
                   for n, s in nodes.items()},
            **workflow,
        )
        self.replies: dict[str, list[Any]] = {}
        self.cost: dict[str, float] = {}
        self.calls: Counter[str] = Counter()
        self.inputs: dict[str, list[list[Any]]] = {}
        self.roots: list[str | None] = []
        self.exec, self.art = InMemoryExecutionStore(), InMemoryArtifactStore()

    async def execute(
        self, task: TaskNode, input_artifacts: list[Artifact], trace_id: str, **_: Any,
    ) -> ExecutionResult:
        node, _, item = task.node_id.partition("::")
        self.calls[node] += 1
        self.inputs.setdefault(node, []).append([a.content for a in input_artifacts])
        self.roots.append(task.config.get("_workspace_root"))
        replies = self.replies.get(node, [f"{node} v{self.calls[node]}"])
        reply = replies[min(self.calls[node], len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return ExecutionResult(
            artifacts=[Artifact(
                id=f"art_{task.node_id}_{self.calls[node]}_{task.run_id}", run_id=task.run_id,
                type="out", content=reply, lineage=Lineage(produced_by=task.node_id),
            )],
            cost=CostRecord(
                id=f"c_{task.node_id}_{self.calls[node]}_{task.run_id}", run_id=task.run_id,
                task_id=task.node_id, cost=self.cost.get(node, 0.0), source="agent_report",
            ),
        )

    async def health(self) -> str:
        return "ok"

    async def cancel(self, task_id: str) -> None:
        pass

    def ready(self, engine: Any) -> Any:
        engine.dispatcher.register_adapter("local://node", self)
        engine.dispatcher.register_adapter("human://approve", self)
        return engine

    async def run(self, **options: Any) -> RunSummary:
        return await self.ready(
            Orchestrator(self.art, self.exec, **options)).run_workflow(self.spec)

    async def resume(self, run_id: str) -> RunSummary:
        engine = self.ready(ResumeEngine(self.exec, self.art))
        return (await engine.resume(run_id, spec=self.spec)).summary


LOOP = {"target": "plan", "when": "${review.out} == NO", "max_iterations": 3}


async def test_condition_of_a_foreach_node() -> None:
    s = Script({"plan": {}, "gate": {}, "sum": {"depends_on": ["work"]}, "work": {
        "foreach": "plan", "depends_on": ["gate"], "when": "${gate.out} == yes"}})
    s.replies = {"plan": [["a", "b"]], "gate": ["no"]}

    summary = await s.run()

    assert s.calls["work"] == 0
    assert (summary.status, summary.skipped_nodes) == ("completed", 1)


async def test_workers_have_the_workspace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    s = Script({"plan": {}, "work": {"foreach": "plan", "workspace": "write"}},
               workspace={"source": "empty"})
    s.replies = {"plan": [["a"]]}

    await s.run()

    assert s.roots[0] is None and s.roots[1]  # plan did not ask for it, the worker did


async def test_estimate_of_the_workers_is_checked_before_they_start() -> None:
    s = Script({"plan": {}, "work": {"foreach": "plan", "cost": {"estimate": 0.1}}},
               budget={"max_cost": 0.15, "policy": "stop"})
    s.replies = {"plan": [["a", "b"]]}

    assert (await s.run()).status == "failed"
    assert s.calls["work"] == 0


async def test_foreach_in_a_loop_expands_again() -> None:
    s = Script({
        "plan": {}, "work": {"foreach": "plan", "item_key": "$.id"},
        "review": {"depends_on": ["work"], "back_edge": LOOP},
        "publish": {"depends_on": ["work", "review"]},
    })
    s.replies = {
        "plan": [[{"id": 1, "n": "a"}, {"id": 2, "n": "b"}], [{"id": 1, "n": "c"}]],
        "review": ["NO", "YES"],
    }

    summary = await s.run()

    assert summary.status == "completed"
    assert sorted(i[0]["n"] for i in s.inputs["work"]) == ["a", "b", "c"]
    assert s.inputs["publish"][0][0]["results"] == ["work v3"]
    # The item of the first round is still what it was
    items = [a.content["n"] for a in await s.art.list_by_run(summary.run_id)
             if a.type == "foreach_item"]
    assert sorted(items) == ["a", "b", "c"]


async def test_a_foreach_node_sent_back_itself() -> None:
    s = Script({
        "plan": {}, "work": {"foreach": "plan"},
        "review": {"depends_on": ["work"], "back_edge": {**LOOP, "target": "work"}},
    })
    s.replies = {"plan": [["a", "b"]], "review": ["NO", "YES"]}

    assert (await s.run()).status == "completed"
    assert (s.calls["plan"], s.calls["work"], s.calls["review"]) == (1, 4, 2)


async def test_second_resume_does_not_pay_for_the_workers_again() -> None:
    s = Script({"plan": {}, "work": {"foreach": "plan"}, "sum": {"depends_on": ["work"]}})
    s.replies = {"plan": [["a", "b"]], "sum": [ValueError("no"), ValueError("no"), "done"]}

    first = await s.run()
    second = await s.resume(first.run_id)
    third = await s.resume(second.run_id)

    assert third.status == "completed"
    assert (s.calls["plan"], s.calls["work"], s.calls["sum"]) == (1, 2, 3)
    assert sorted(s.inputs["sum"][2][0]["results"]) == ["work v1", "work v2"]


def test_foreach_with_a_back_edge_of_its_own_is_invalid() -> None:
    s = Script({"plan": {}, "work": {
        "foreach": "plan", "depends_on": ["plan"], "back_edge": LOOP}})
    assert any("cannot have a back_edge" in e for e in validate_workflow(s.spec))


async def test_a_node_next_to_a_loop_runs_once_on_the_last_round() -> None:
    s = Script({
        "plan": {}, "review": {"depends_on": ["plan"], "back_edge": LOOP},
        "translate": {"depends_on": ["plan"]},
        "publish": {"depends_on": ["plan", "translate", "review"]},
    })
    s.replies = {"review": ["NO", "YES"]}

    assert (await s.run()).status == "completed"
    assert s.inputs["translate"] == [["plan v2"]]
    assert s.inputs["publish"] == [["plan v2", "translate v1", "YES"]]


async def test_two_loops_next_to_each_other_do_not_wait_forever() -> None:
    s = Script({
        "plan": {}, "review": {"depends_on": ["plan"], "back_edge": LOOP},
        "other": {"depends_on": ["plan"], "back_edge": {
            "target": "plan", "when": "${other.out} == NO"}},
    })
    s.replies = {"review": ["YES"], "other": ["YES"]}

    summary = await asyncio.wait_for(s.run(), timeout=5)

    assert (summary.status, summary.completed_nodes) == ("completed", 3)


async def test_answer_fail_at_the_limit_stops_the_run(monkeypatch) -> None:
    s = Script({
        "plan": {}, "publish": {"depends_on": ["review"]},
        "review": {"depends_on": ["plan"], "back_edge": {**LOOP, "max_iterations": 1}},
    })
    s.replies = {"review": ["NO"]}
    monkeypatch.setattr("binex.runtime.back_edge.click.prompt", lambda *a, **k: "f")

    summary = await s.run(interactive=True)

    assert summary.status == "failed"
    assert s.calls["publish"] == 0
    last = [r for r in await s.exec.list_records(summary.run_id) if r.task_id == "review"][-1]
    assert (last.status.value, last.error) == (
        "failed", "failed by the user: the maximum of iterations was reached")


async def test_node_budget_in_a_loop_counts_its_spend_once() -> None:
    s = Script({
        "plan": {"budget": 0.9}, "review": {"depends_on": ["plan"], "back_edge": LOOP},
    }, budget={"max_cost": 1.0, "policy": "stop"})
    s.replies, s.cost = {"review": ["NO", "NO", "YES"]}, {"plan": 0.25}

    assert (await s.run()).status == "completed"
    assert s.calls["plan"] == 3


async def test_own_timeout_error_with_a_heartbeat_is_kept() -> None:
    loop = asyncio.get_running_loop()
    s = Script({"plan": {"heartbeat_timeout_ms": 5000}})
    s.replies = {"plan": [TimeoutError("feed.example.com: connect timed out")]}

    start = loop.time()
    summary = await s.run()

    assert loop.time() - start < 2
    record = (await s.exec.list_records(summary.run_id))[0]
    assert "feed.example.com" in (record.error or "")


async def test_deadline_is_a_hard_limit_with_a_heartbeat() -> None:
    async def slow(task: TaskNode, inputs: list[Artifact]) -> list[Artifact]:
        await asyncio.sleep(3)
        return []

    loop = asyncio.get_running_loop()
    orch = Orchestrator(InMemoryArtifactStore(), InMemoryExecutionStore())
    orch.dispatcher.register_adapter("local://slow", LocalPythonAdapter(slow))
    start = loop.time()
    summary = await orch.run_workflow(WorkflowSpec(name="w", nodes={"n": {
        "agent": "local://slow", "outputs": ["o"],
        "heartbeat_timeout_ms": 10_000, "deadline_ms": 200}}))

    assert summary.status == "failed"
    assert loop.time() - start < 2


async def test_a_new_assertion_is_checked_on_a_cached_output() -> None:
    s = Script({"plan": {"cache": True}, "publish": {"depends_on": ["plan"]}})
    await s.run()
    s.spec.nodes["plan"].assertions = WorkflowSpec(name="x", nodes={"n": {
        "agent": "local://node", "outputs": ["o"], "assertions": [{"contains": "GOODBYE"}],
    }}).nodes["n"].assertions

    summary = await s.run()

    assert summary.status == "failed"
    assert (s.calls["plan"], s.calls["publish"]) == (1, 1)  # cached, and stopped there
    record = (await s.exec.list_records(summary.run_id))[0]
    assert record.assertions and record.assertions[0].status == "failed"


@pytest.mark.parametrize(("node", "options", "asked"), [
    ({}, {"cache": True}, 2),  # an approval of another run is not one for this run
    ({"cache": True}, {}, 1),
    ({}, {"cache": True, "offline": True}, 1),
])
async def test_approval_and_the_cache(node: dict, options: dict, asked: int) -> None:
    s = Script({"plan": {"agent": "human://approve", **node}})
    s.replies = {"plan": ["approved"]}
    await s.run(cache=True)
    await s.run(**options)
    assert s.calls["plan"] == asked

