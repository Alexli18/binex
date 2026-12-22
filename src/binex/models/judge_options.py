"""Options for an LLM judge call (#171), shared by both eval judges."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class JudgeOptions(BaseModel):
    """``judge_options:`` on a node assertion, ``options:`` on an ``llm_judge``.

    Unknown keys are rejected: a mistyped option must not be silently ignored.
    API keys are deliberately not an option; they stay in the environment.
    """

    model_config = ConfigDict(extra="forbid")

    # Passed through to LiteLLM when set
    max_tokens: int | None = Field(default=None, gt=0)
    reasoning_effort: str | None = None
    extra_body: dict[str, Any] | None = None
    timeout: float | None = Field(default=None, gt=0)  # seconds, per attempt
    api_base: str | None = None
    # None: not sent. A 0 is also left out for a model that does not accept it (#176)
    temperature: float | None = Field(default=0, ge=0)

    # Where the judge writes its verdict: before or after its reasoning
    verdict: Literal["first", "last"] = "first"

    # Total attempts on a transient failure (429, 5xx, timeout, connection)
    max_attempts: int = Field(default=3, ge=1)
    # Requests per minute, shared by all judges of this model in the process
    rpm: float | None = Field(default=None, gt=0)

    def call_kwargs(self) -> dict[str, Any]:
        """The options that go to ``litellm.acompletion``."""
        return self.model_dump(
            include={
                "max_tokens", "reasoning_effort", "extra_body", "timeout", "api_base",
                "temperature",
            },
            exclude_none=True,
        )


__all__ = ["JudgeOptions"]
