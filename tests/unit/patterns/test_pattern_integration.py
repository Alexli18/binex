import pytest

from binex.patterns.models import VALID_PATTERNS
from binex.workflow_spec.loader import load_workflow_from_string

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


def test_ignored_fields_are_named(caplog: pytest.LogCaptureFixture) -> None:
    load_workflow_from_string(CRITIC_YAML)
    assert "ignores" not in caplog.text
    load_workflow_from_string(CRITIC_YAML.replace(
        "    pattern: critic\n", "    pattern: critic\n    when: 'true'\n    cache: true\n"))
    assert "Node 'researcher': a pattern node ignores: cache, when" in caplog.text
