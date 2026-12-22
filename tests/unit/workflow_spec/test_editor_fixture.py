"""The visual editor's round-trip fixture covers every workflow field (#178).

The frontend test (ui/src/lib/workflow-graph.test.ts) proves the editor keeps the
fields in the fixture. This one proves the fixture has all of them, so a new
backend field cannot be lost by the editor unnoticed.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from binex.models.workflow import NodeSpec, WorkflowSpec

FIXTURE = Path(__file__).parents[3] / "ui/src/lib/__fixtures__/all-fields.yaml"
# Set by the loader, never written in a file.
NOT_IN_FILES = {"source_path"}


def test_fixture_uses_every_field_and_is_valid() -> None:
    raw = yaml.safe_load(FIXTURE.read_text())

    assert set(WorkflowSpec.model_fields) - NOT_IN_FILES == set(raw)
    used = {field for node in raw["nodes"].values() for field in node}
    assert set(NodeSpec.model_fields) == used
    WorkflowSpec(**raw)
