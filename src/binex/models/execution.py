"""ExecutionRecord and RunSummary domain models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from binex.models.assertion import AssertionResult
from binex.models.task import TaskStatus


class ExecutionRecord(BaseModel):
    """Metadata about a single node execution."""

    id: str
    run_id: str
    task_id: str
    parent_task_id: str | None = None
    agent_id: str
    status: TaskStatus
    input_artifact_refs: list[str] = Field(default_factory=list)
    output_artifact_refs: list[str] = Field(default_factory=list)
    # The run that stored the outputs, when they came from the node cache (#235)
    output_run_id: str | None = None
    prompt: str | None = None
    model: str | None = None
    requested_model: str | None = None  # model the node asked for
    actual_model: str | None = None     # model that served the response (fallback-aware)
    tool_calls: list[dict[str, Any]] | None = None
    latency_ms: int
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    trace_id: str
    error: str | None = None
    trace_events: list[dict[str, Any]] | None = None
    # Assertion results (#181). None: the node has none, or the run is older than
    # this field. Empty: declared, but the node failed before they were checked.
    assertions: list[AssertionResult] | None = None


class RunSummary(BaseModel):
    """Summary of a complete workflow run."""

    run_id: str
    workflow_name: str
    workflow_path: str | None = None
    status: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    total_nodes: int
    completed_nodes: int = 0
    failed_nodes: int = 0
    skipped_nodes: int = 0
    forked_from: str | None = None
    forked_at_step: str | None = None
    resumed_from: str | None = None
    workflow_hash: str | None = None
    total_cost: float = 0.0
    git_sha: str | None = None      # commit the workflow ran at (for history bisect, #72)
    git_dirty: bool = False         # working tree had uncommitted changes at run time
    observed: bool = False          # captured via observe() rather than orchestrated (#73)
    eval_suite_id: str | None = None  # eval suite that produced this run (020)
    eval_case_id: str | None = None   # eval case within the suite (020)
    source: str | None = None         # "otel-import" for imported runs; None for native


__all__ = ["ExecutionRecord", "RunSummary"]
