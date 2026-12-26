"""TaskNode, TaskStatus, and RetryPolicy domain models."""

from __future__ import annotations

import enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class TaskStatus(enum.StrEnum):
    """Lifecycle states for a task node."""

    REQUESTED = "requested"
    ACCEPTED = "accepted"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @classmethod
    def valid_transitions(cls) -> dict[TaskStatus, set[TaskStatus]]:
        return {
            cls.REQUESTED: {cls.ACCEPTED},
            cls.ACCEPTED: {cls.RUNNING},
            cls.RUNNING: {cls.COMPLETED, cls.FAILED, cls.CANCELLED, cls.TIMED_OUT},
            cls.FAILED: {cls.REQUESTED},
            cls.COMPLETED: set(),
            cls.CANCELLED: set(),
            cls.TIMED_OUT: set(),
        }


class RetryPolicy(BaseModel):
    """Retry configuration for a task node.

    ``max_retries`` is the total number of attempts, despite its name: 1 means
    no retries. 0 is read as "no retries" too (#191).
    """

    max_retries: int = Field(default=1, ge=0)
    backoff: Literal["fixed", "exponential"] = "exponential"


class TaskNode(BaseModel):
    """Runtime representation of a node during execution."""

    id: str
    run_id: str
    node_id: str
    agent: str
    system_prompt: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    status: TaskStatus = TaskStatus.REQUESTED
    input_artifact_refs: list[str] = Field(default_factory=list)
    output_artifact_refs: list[str] = Field(default_factory=list)
    attempt: int = 1
    retry_policy: RetryPolicy | None = None
    deadline_ms: int | None = None
    deadline_source: str | None = None  # where the limit was set, for the error text
    tools: list[Any] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    # What the node's adapter was built with, see adapters.base.adapter_settings
    adapter_settings: dict[str, Any] | None = None


__all__ = ["RetryPolicy", "TaskNode", "TaskStatus"]
