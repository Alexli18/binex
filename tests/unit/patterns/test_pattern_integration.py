import re
from pathlib import Path

import pytest

from binex.patterns.models import VALID_PATTERNS
from binex.workflow_spec.loader import load_workflow_from_string
from binex.workflow_spec.validator import validate_workflow

CRITIC_YAML = """
name: test-critic
nodes:
  researcher:
    pattern: critic
    agent: llm://claude-sonnet-4-6
    system_prompt: "Research AI safety"
    config:
      rounds: 2
    outputs: [report]
  writer:
    agent: llm://claude-sonnet-4-6
    depends_on: [researcher]
    system_prompt: "Write article from research"
    outputs: [article]
"""


class TestPatternYAMLIntegration:
    def test_critic_expands_in_workflow(self):
        spec = load_workflow_from_string(CRITIC_YAML, fmt="yaml")
        # Pattern node replaced by 3 sub-nodes
        assert "researcher" not in spec.nodes
        assert "researcher.draft" in spec.nodes
        assert "researcher.critique" in spec.nodes
        assert "researcher.refine" in spec.nodes
        # Writer depends on exit node
        assert "researcher.refine" in spec.nodes["writer"].depends_on

    def test_dag_builds_after_expansion(self):
        from binex.graph.dag import DAG
        spec = load_workflow_from_string(CRITIC_YAML, fmt="yaml")
        dag = DAG.from_workflow(spec)
        order = dag.topological_order()
        assert order.index("researcher.draft") < order.index("researcher.critique")
        assert order.index("researcher.critique") < order.index("researcher.refine")
        assert order.index("researcher.refine") < order.index("writer")

    def test_no_pattern_nodes_unchanged(self):
        plain_yaml = """
name: test-plain
nodes:
  a:
    agent: llm://m
    outputs: [x]
  b:
    agent: llm://m
    depends_on: [a]
    outputs: [y]
"""
        spec = load_workflow_from_string(plain_yaml, fmt="yaml")
        assert "a" in spec.nodes
        assert "b" in spec.nodes
        assert len(spec.nodes) == 2


@pytest.mark.parametrize("pattern", sorted(VALID_PATTERNS))
def test_assertions_go_to_the_step_with_the_output(pattern: str) -> None:
    spec = load_workflow_from_string(f"""
name: x
nodes:
  a: {{pattern: {pattern}, agent: "llm://m", outputs: [final], assertions: [{{contains: ok}}]}}
""")
    [checked] = [n for n in spec.nodes.values() if n.assertions]
    assert checked.outputs == ["final"] and checked.assertions[0].contains == "ok"


def test_workflow_settings_survive_the_expansion() -> None:
    settings = "concurrency: {openai: 1}\nworkspace: {source: copy, path: .}\n"
    no_pattern = CRITIC_YAML.replace("pattern: critic", "cache: true")
    plain = load_workflow_from_string(settings + no_pattern)
    expanded = load_workflow_from_string(settings + CRITIC_YAML)
    assert expanded.concurrency is not None and expanded.workspace is not None
    assert expanded.model_dump(exclude={"nodes"}) == plain.model_dump(exclude={"nodes"})


def _load(node: str, rest: str = ""):
    return load_workflow_from_string(
        f'name: x\nnodes:\n  a: {{agent: "llm://m", outputs: [final], {node}}}\n{rest}')


def test_unsupported_fields_are_refused() -> None:
    with pytest.raises(ValueError, match="'a': a pattern node does not support: max_items, wor"):
        _load("pattern: critic, workspace: write, max_items: 3")


def test_execution_settings_reach_every_step() -> None:
    spec = _load(
        "pattern: critic, cache: true, deadline_ms: 9, fallbacks: ['llm://z'], "
        "tools: ['builtin://calculator'], retry_policy: {max_retries: 2, backoff: fixed}, "
        "config: {temperature: 0.3, rounds: 1, steps: {critique: {max_retries: 5}}}")
    assert len(spec.nodes) == 3
    for node in spec.nodes.values():
        assert (node.cache, node.deadline_ms, node.fallbacks) == (True, 9, ["llm://z"])
        assert node.tools == ["builtin://calculator"]
        assert node.config["temperature"] == 0.3
        assert "rounds" not in node.config and "steps" not in node.config
        assert node.retry_policy is not None and node.retry_policy.backoff == "fixed"
    retries = {k: n.retry_policy.max_retries for k, n in spec.nodes.items()}
    assert retries == {"a.draft": 2, "a.critique": 5, "a.refine": 2}


@pytest.mark.parametrize(("pattern", "step"), [
    ("critic", "a.refine"), ("scatter", "a.reducer"),
    # The last step of these only reviews; the schema is for what it reviews
    ("reflexion", "a.actor"), ("plan_execute", "a.executor"),
])
def test_output_schema_is_for_the_step_that_writes_the_result(pattern: str, step: str) -> None:
    spec = _load(f"pattern: {pattern}, output_schema: {{type: object}}")
    assert [k for k, n in spec.nodes.items() if n.output_schema] == [step]


def test_references_point_to_the_last_step() -> None:
    spec = _load("pattern: critic", """
  b: {agent: "llm://m", outputs: [o], depends_on: [a], when: "${a.final} == yes",
      inputs: {x: "see ${a.final}", y: ["${a.final}"], z: "${user.a}"}}
  c: {agent: "llm://m", outputs: [o], depends_on: [a], foreach: a}
""")
    b = spec.nodes["b"]
    assert b.inputs == {
        "x": "see ${a.refine.final}", "y": ["${a.refine.final}"], "z": "${user.a}"}
    assert b.when == "${a.refine.final} == yes"
    assert spec.nodes["c"].foreach == "a.refine"
    assert validate_workflow(spec) == []


def test_reference_to_an_unknown_output_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown output 'nope' on node 'a'"):
        _load("pattern: critic", '  b: {agent: "llm://m", outputs: [o], depends_on: [a], '
                                 'inputs: {x: "${a.nope}"}}\n')


@pytest.mark.parametrize(("steps", "error"), [
    ("{pro: {prompt: x}}", "unknown step.*: pro. This pattern has: agent_1, agent_2, collector"),
    ("{judge: {system_prompt: x}}", "invalid config.steps"),
    ("[judge]", "must be a mapping"),
])
def test_wrong_steps_are_refused(steps: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        _load(f"pattern: debate, config: {{steps: {steps}}}")


def test_one_entry_for_all_numbered_steps() -> None:
    spec = _load("pattern: debate, config: {steps: "
                 "{agent: {prompt: ALL}, agent_2: {prompt: TWO}}}")
    assert spec.nodes["a.agent_1"].system_prompt == "ALL"
    assert spec.nodes["a.agent_2"].system_prompt == "TWO"


def test_settings_of_a_removed_agent_do_not_break_the_workflow(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The visual editor leaves them in the file when the number is lowered."""
    spec = _load("pattern: debate, config: {agents: 2, steps: {agent_3: {prompt: x}}}")
    assert "a.agent_3" not in spec.nodes
    assert "settings unused: agent_3" in caplog.text


DOC = Path(__file__).parents[3] / "docs/features/patterns.md"
EXAMPLES = re.findall(r"```yaml\n(.*?)```", DOC.read_text(), re.S)


@pytest.mark.parametrize("example", EXAMPLES, ids=range(len(EXAMPLES)))
def test_documented_examples_load(example: str) -> None:
    if "nodes:" not in example:
        body = "".join(f"    {line}\n" for line in example.splitlines())
        example = f"nodes:\n  example:\n{body}"
    if not example.startswith("name:"):
        example = f"name: example\n{example}"
    assert validate_workflow(load_workflow_from_string(example)) == []


def test_every_pattern_is_documented() -> None:
    documented = {p for e in EXAMPLES for p in re.findall(r"pattern: (\w+)", e)}
    assert documented == VALID_PATTERNS
