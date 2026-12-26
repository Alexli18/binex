"""LLMAdapter — direct LLM calls via litellm."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import litellm

from binex.adapters.base import ChargedAdapterError, literal_inputs
from binex.llm_retry import call_with_retry, no_sdk_retry
from binex.llm_retry import fallback_reason as _fallback_reason
from binex.llm_runtime import quiet_litellm
from binex.models.agent import AgentHealth
from binex.models.artifact import Artifact, Lineage
from binex.models.cost import CostRecord, CostSource, ExecutionResult
from binex.models.task import TaskNode
from binex.models.workflow import CREDENTIALS_OF
from binex.tools import resolve_tools, run_tool_call

quiet_litellm()

logger = logging.getLogger(__name__)


class EmptyModelOutputError(ChargedAdapterError):
    """The model's final reply had no content (#157). Its spend is attached."""


class ToolLoopError(ChargedAdapterError, RuntimeError):
    """The tool loop failed after replies were paid for and tools ran (#223)."""


def _final_finish_reason(response: Any) -> str | None:
    try:
        reason = response.choices[0].finish_reason
    except (AttributeError, IndexError, TypeError):
        return None
    return str(reason) if reason else None


def _provider(model: str) -> str:
    try:
        return str(litellm.get_llm_provider(model)[1])
    except Exception:  # litellm does not know the model
        return model.partition("/")[0]


TOOL_RESULT_RECORD_CHARS = 2000
_CREDENTIALS = ("api_key", "api_base")


def _tool_call_record(
    round_: int, name: str, arguments: dict[str, Any] | None, result: str, error: str | None,
) -> dict[str, Any]:
    """One entry of ExecutionRecord.tool_calls (#155)."""
    record: dict[str, Any] = {
        "round": round_, "name": name, "arguments": arguments,
        "result": result[:TOOL_RESULT_RECORD_CHARS],
    }
    if len(result) > TOOL_RESULT_RECORD_CHARS:
        record["result_truncated"] = True
    if error is not None:
        record["error"] = error
    return record


def _check_not_empty(
    content: Any, response: Any, cost: CostRecord | None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> None:
    """Fail the node on an empty final reply instead of passing ``null`` on.

    A reasoning model that spends all of ``max_tokens`` on reasoning returns
    ``content=None`` with ``finish_reason="length"``; that used to complete the
    node with a null artifact.
    """
    if content is not None and (not isinstance(content, str) or content.strip()):
        return
    reason = _final_finish_reason(response)
    if reason == "length":
        detail = "finish_reason: length — the token limit was reached; raise max_tokens"
    else:
        detail = f"finish_reason: {reason or 'unknown'}"
    raise EmptyModelOutputError(
        f"model returned no content ({detail})", cost=cost, tool_calls=tool_calls or None,
    )


@dataclass
class _Spent:
    """What an execution has received so far: kept when it is stopped halfway."""

    model: str  # that answered last
    responses: list[Any] = field(default_factory=list)


MAX_RETRIES = 3
RETRY_BACKOFF = 2  # seconds, doubles each attempt


def _is_binary(artifact: Any) -> bool:
    """True if an artifact carries a binary envelope (#76)."""
    c = getattr(artifact, "content", None)
    return isinstance(c, dict) and c.get("kind") == "binary"


def _input_label(task: TaskNode, art: Artifact) -> str:
    """The name of the step for an input from the same pattern: `refine` must
    tell the draft from the critique (#207). Otherwise the artifact's type."""
    group = task.config.get("_pattern_group")
    produced_by = art.lineage.produced_by
    if group and art.type != "previous_round" and produced_by.startswith(f"{group}."):
        return produced_by.removeprefix(f"{group}.")
    return art.type


class LLMAdapter:
    """Adapter for direct LLM calls without an agent server."""

    supports_streaming = True
    supports_tool_call_log = True
    supports_cost_log = True

    def __init__(
        self,
        model: str,
        prompt_template: str | None = None,
        *,
        api_base: str | None = None,
        api_key: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        workflow_dir: str | None = None,
        mcp_manager: Any | None = None,
    ) -> None:
        self._model = model
        self._prompt_template = prompt_template
        self._api_base = api_base
        self._api_key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._workflow_dir = workflow_dir
        self._mcp_manager = mcp_manager

    @staticmethod
    def _is_mcp_placeholder(t: Any) -> bool:
        """Check if a tool is an MCP placeholder."""
        val = getattr(t, "_mcp_server", None)
        return isinstance(val, str)

    async def _expand_mcp_tools(
        self, tools: list[Any],
    ) -> list[Any]:
        """Expand MCP placeholder tools into actual tool definitions."""
        if self._mcp_manager is None:
            return [t for t in tools if not self._is_mcp_placeholder(t)]

        expanded: list[Any] = []
        for t in tools:
            if self._is_mcp_placeholder(t):
                server_name = t._mcp_server
                mcp_tools = await self._mcp_manager.get_tools(server_name)
                expanded.extend(mcp_tools)
            else:
                expanded.append(t)
        return expanded

    def _build_completion_kwargs(
        self, messages: list[dict[str, Any]], config: dict[str, Any] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Build kwargs dict for litellm.acompletion, including optional params.

        *config* is that of the node being executed. It wins over the adapter's
        own values: nodes with the same model share one adapter (#206).
        """
        model = model or self._model
        kwargs: dict[str, Any] = {"model": model, "messages": messages}
        optional = {
            "api_base": self._api_base,
            "api_key": self._api_key,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
        }
        for key, default in optional.items():
            value = (config or {}).get(key)
            if value is None:
                value = default
            if value is not None:
                kwargs[key] = value
        # The model may have been replaced, by a replay or a step of a pattern
        owner = (config or {}).get(CREDENTIALS_OF, self._model).removeprefix("llm://")
        if any(name in kwargs for name in _CREDENTIALS) and _provider(model) != _provider(owner):
            for name in _CREDENTIALS:
                kwargs.pop(name, None)
        return kwargs

    def _switch_model(
        self, kwargs: dict[str, Any], model: str, config: dict[str, Any],
    ) -> None:
        """Point *kwargs* at *model*, one of the node's fallback chain.

        The node's ``api_key`` and ``api_base`` belong to the provider of its own
        model. Another provider must not see that key; it uses its environment.
        """
        own = self._build_completion_kwargs([], config, model)
        kwargs["model"] = model
        for name in _CREDENTIALS:
            kwargs.pop(name, None)
            if name in own:
                kwargs[name] = own[name]

    def _maybe_add_structured_output(
        self, kwargs: dict[str, Any], output_schema: dict[str, Any] | None,
    ) -> None:
        """Step 2: ask the provider for schema-conformant output when supported.

        Detected per-model; silently skipped where the provider doesn't support
        it, so malformed output mostly never happens in the first place.
        """
        if not output_schema:
            return
        try:
            supported = litellm.supports_response_schema(self._model)
        except Exception:
            supported = False
        if supported:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": output_schema},
            }

    async def _repair_feedback_loop(
        self,
        messages: list[dict[str, Any]],
        base_kwargs: dict[str, Any],
        content: Any,
        output_schema: dict[str, Any],
        max_attempts: int,
        responses: list[Any],
    ) -> tuple[Any, dict[str, Any] | None]:
        """Step 3: re-ask the model to fix schema-invalid output, in context.

        Returns (final_content, repair_metadata). Deterministic repair runs first
        (0 tokens); only genuinely invalid output triggers a model call. Every
        reply is added to ``responses`` at once so its cost is counted.
        """
        from binex.runtime.schema_validator import validate_output

        validation = validate_output(content, output_schema)
        if validation.valid:
            if validation.repaired and isinstance(content, str):
                return (
                    json.dumps(validation.normalized),
                    {"repair_attempts": 0, "repair_step": "deterministic"},
                )
            return content, None

        convo = [*messages, {"role": "assistant", "content": content}]
        for attempt in range(1, max_attempts + 1):
            errors = "; ".join(validation.errors)
            convo.append({
                "role": "user",
                "content": (
                    f"Your previous output failed schema validation: {errors}. "
                    "Return ONLY valid JSON matching the schema — no prose, no code fences."
                ),
            })
            kwargs = {**base_kwargs, "messages": convo}
            response = await self._completion_with_retry(**kwargs)
            responses.append(response)
            content = response.choices[0].message.content
            convo.append({"role": "assistant", "content": content})

            validation = validate_output(content, output_schema)
            if validation.valid:
                final = (
                    json.dumps(validation.normalized)
                    if isinstance(content, str) else content
                )
                return final, {
                    "repair_attempts": attempt, "repair_step": "feedback",
                }

        return content, {
            "repair_attempts": max_attempts, "repair_step": "feedback",
            "repaired": False, "validation_errors": validation.errors,
        }

    async def _escalate_repair(
        self,
        messages: list[dict[str, Any]],
        kwargs: dict[str, Any],
        output_schema: dict[str, Any],
        repair_attempts: int,
        task: TaskNode,
        spent: _Spent,
    ) -> tuple[Any, dict[str, Any]] | None:
        """On repair exhaustion, retry the repair ladder on later chain models.

        Returns (content, metadata) from the first model that repairs
        successfully — or the last model's result if all are exhausted. Returns
        None when there is nothing further to escalate to. ``BINEX_NO_FALLBACK``
        disables escalation, like ordinary fallback.
        """
        import os

        if os.environ.get("BINEX_NO_FALLBACK"):
            return None
        chain = [self._model, *(task.config.get("fallbacks") or [])]
        try:
            start = chain.index(spent.model) + 1
        except ValueError:
            return None
        if start >= len(chain):
            return None

        exhausted = spent.model
        last: tuple[Any, dict[str, Any]] | None = None
        for model in chain[start:]:
            self._switch_model(kwargs, model, task.config)
            try:
                response = await self._completion_with_retry(**kwargs)
            except Exception as exc:
                # A transport error on an escalation target: skip to the next.
                if _fallback_reason(exc) is not None:
                    continue
                raise
            spent.responses.append(response)
            spent.model = model
            content = response.choices[0].message.content
            content, meta = await self._repair_feedback_loop(
                messages, kwargs, content, output_schema, repair_attempts, spent.responses,
            )
            result_meta: dict[str, Any] = {
                **(meta or {}),
                "escalated": "schema_repair_exhausted",
                "escalated_to": model,
            }
            logger.warning(
                "Repair escalation: %s → %s (schema repair exhausted)",
                exhausted, model,
            )
            last = (content, result_meta)
            if not (meta and meta.get("repaired") is False):
                return last  # this model repaired successfully
        return last

    async def _run_tool_loop(
        self,
        messages: list[dict[str, Any]],
        kwargs: dict[str, Any],
        message: Any,
        resolved_tools: list[Any],
        max_rounds: int,
        responses: list[Any],
        calls: list[dict[str, Any]],
    ) -> Any:
        """Execute the tool-calling loop and return the final message.

        Appends to the caller's lists as it goes, so that they survive a failure
        halfway (#223): every reply to ``responses``, and to ``calls`` the record
        of every call (#155): round, name, parsed arguments (None when they were
        not valid JSON), the result (cut to TOOL_RESULT_RECORD_CHARS) and an
        ``error`` when the call failed.
        """
        rounds = 0

        while getattr(message, "tool_calls", None) and resolved_tools:
            rounds += 1
            if rounds > max_rounds:
                raise RuntimeError(f"Exceeded max tool rounds ({max_rounds})")

            messages.append(message.model_dump())

            for tool_call in message.tool_calls:
                func_name = tool_call.function.name
                matching = [t for t in resolved_tools if t.name == func_name]
                parsed: dict[str, Any] | None = None
                error: str | None = None
                try:
                    arguments = json.loads(tool_call.function.arguments)
                    if not isinstance(arguments, dict):
                        raise TypeError("arguments must be a JSON object")
                except (json.JSONDecodeError, TypeError) as exc:
                    # Tell the model what went wrong so it can re-issue the
                    # call, instead of running the tool with `{}` arguments.
                    result = (
                        f"Error: invalid JSON arguments for tool '{func_name}': "
                        f"{exc}. Re-send the call with a valid JSON object."
                    )
                    error = f"invalid JSON arguments: {exc}"
                else:
                    parsed = arguments
                    if matching:
                        try:
                            outcome = await run_tool_call(matching[0], arguments)
                        except asyncio.CancelledError:
                            # A deadline or a cancelled run: the tool did start (#224)
                            calls.append(_tool_call_record(
                                rounds, func_name, parsed, "", "stopped before it finished",
                            ))
                            raise
                        result, error = outcome.result, outcome.error
                    else:
                        result = f"Error: Unknown tool '{func_name}'"
                        error = "unknown tool"
                calls.append(_tool_call_record(rounds, func_name, parsed, result, error))

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result,
                })

            kwargs["messages"] = messages
            response = await self._completion_with_retry(**kwargs)
            message = response.choices[0].message
            responses.append(response)

        return message

    @staticmethod
    def _accumulate_cost(
        responses: list[Any], task: TaskNode, model: str,
    ) -> CostRecord:
        """Calculate total cost from a list of LLM responses."""
        total_cost = 0.0
        total_prompt_tokens = 0
        total_completion_tokens = 0
        source: CostSource = "llm_tokens"
        has_usage = False

        for resp in responses:
            usage = getattr(resp, "usage", None)
            if usage:
                has_usage = True
                total_prompt_tokens += getattr(usage, "prompt_tokens", None) or 0
                total_completion_tokens += getattr(usage, "completion_tokens", None) or 0
                try:
                    total_cost += litellm.completion_cost(completion_response=resp)
                except Exception:
                    source = "llm_tokens_unavailable"

        if not has_usage:
            source = "llm_tokens_unavailable"

        return CostRecord(
            id=f"cost_{uuid.uuid4().hex[:12]}",
            run_id=task.run_id,
            task_id=task.node_id,
            cost=total_cost,
            source=source,
            prompt_tokens=total_prompt_tokens if has_usage else None,
            completion_tokens=total_completion_tokens if has_usage else None,
            model=model,
        )

    async def _streaming_completion(
        self,
        kwargs: dict[str, Any],
        callback: Callable[[str], None] | None = None,
    ) -> tuple[Any, str]:
        """Call litellm with streaming, return (reconstructed_response, full_content)."""
        # One request: on failure the caller falls back to _completion_with_retry.
        stream_kwargs = {
            **kwargs, "stream": True,
            **no_sdk_retry(kwargs["model"], kwargs.get("api_base")),
        }
        chunks: list[Any] = []
        content_parts: list[str] = []

        response = await litellm.acompletion(**stream_kwargs)
        async for chunk in response:
            chunks.append(chunk)
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and getattr(delta, "content", None):
                token = delta.content
                content_parts.append(token)
                if callback:
                    callback(token)

        full_content = "".join(content_parts)
        # Rebuild response for cost calculation
        rebuilt = litellm.stream_chunk_builder(chunks)
        return rebuilt, full_content

    async def _node_tools(self, task: TaskNode) -> list[Any]:
        """The tools the model may call: those of the node, then the workspace's."""
        tools: list[Any] = []
        if task.tools:
            tools = await self._expand_mcp_tools(resolve_tools(
                task.tools, workflow_dir=self._workflow_dir, mcp_manager=self._mcp_manager,
            ))
        # Workspace file tools (#75): jailed to the run's workspace root.
        ws_root = task.config.get("_workspace_root")
        if ws_root:
            from pathlib import Path

            from binex.runtime.workspace import Workspace
            from binex.runtime.workspace_tools import make_workspace_tools

            tools = tools + make_workspace_tools(Workspace(run_id="", root=Path(ws_root)))
        return tools

    @staticmethod
    def _reply_artifact(
        task: TaskNode, input_artifacts: list[Artifact], content: Any,
        metadata: dict[str, Any] | None = None,
    ) -> Artifact:
        return Artifact(
            id=f"art_{uuid.uuid4().hex[:12]}",
            run_id=task.run_id,
            type="llm_response",
            content=content,
            metadata=metadata,
            lineage=Lineage(
                produced_by=task.node_id,
                derived_from=[a.id for a in input_artifacts],
            ),
        )

    async def execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        trace_id: str,
        *,
        stream: bool = False,
        stream_callback: Callable[[str], None] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        cost_log: list[CostRecord] | None = None,
    ) -> ExecutionResult:
        spent = _Spent(self._model)
        try:
            return await self._execute(
                task, input_artifacts, spent, [] if tool_calls is None else tool_calls,
                stream=stream, stream_callback=stream_callback,
            )
        except ChargedAdapterError:
            raise  # says itself what it has cost
        except BaseException:  # a cancellation is how a deadline arrives
            if cost_log is not None and spent.responses:
                cost_log.append(self._accumulate_cost(spent.responses, task, spent.model))
            raise

    async def _execute(
        self,
        task: TaskNode,
        input_artifacts: list[Artifact],
        spent: _Spent,
        tool_calls: list[dict[str, Any]],
        *,
        stream: bool,
        stream_callback: Callable[[str], None] | None,
    ) -> ExecutionResult:
        user_content = self._build_user_content(task, input_artifacts)

        messages: list[dict[str, Any]] = []
        if task.system_prompt:
            messages.append({"role": "system", "content": task.system_prompt})
        messages.append({"role": "user", "content": user_content})

        kwargs = self._build_completion_kwargs(messages, task.config)

        # Auto-repair setup (issue #65)
        output_schema = task.config.get("output_schema")
        repair_cfg = task.config.get("repair") or {}
        repair_attempts = int(repair_cfg.get("max_attempts", 0))
        self._maybe_add_structured_output(kwargs, output_schema)

        # Tool calling setup
        max_tool_rounds = task.config.get("max_tool_rounds", 10)
        resolved_tools = await self._node_tools(task) if max_tool_rounds > 0 else []
        if resolved_tools:
            kwargs["tools"] = [t.to_openai_schema() for t in resolved_tools]

        # Streaming mode (only for non-tool-calling initial request)
        message: Any = None
        fallback_events: list[dict[str, str]] = []
        if stream and not resolved_tools:
            try:
                response, content = await self._streaming_completion(kwargs, stream_callback)
                spent.responses.append(response)
            except Exception as exc:
                logger.warning("Streaming failed, falling back to non-streaming: %s", exc)

        # Non-streaming path, with model fallback (issue #66).
        if not spent.responses:
            response, spent.model, fallback_events = await self._complete_with_fallback(
                kwargs, task,
            )
            spent.responses.append(response)
            message = response.choices[0].message
            content = message.content

        # Run tool-calling loop if needed
        used_tools = bool(getattr(message, "tool_calls", None) and resolved_tools)
        if used_tools:
            try:
                message = await self._run_tool_loop(
                    messages, kwargs, message, resolved_tools, max_tool_rounds,
                    spent.responses, tool_calls,
                )
                content = message.content
            except TimeoutError:
                raise  # the dispatcher does not retry it
            except Exception as exc:
                raise ToolLoopError(
                    str(exc),
                    cost=self._accumulate_cost(spent.responses, task, spent.model),
                    tool_calls=tool_calls or None,
                ) from exc

        repair_metadata: dict[str, Any] | None = None

        # Step 3: schema-repair feedback loop (structured-output nodes without tools).
        if output_schema and repair_attempts > 0 and not used_tools:
            content, repair_metadata = await self._repair_feedback_loop(
                messages, kwargs, content, output_schema, repair_attempts, spent.responses,
            )

            # Escalation (#67): repair exhausted on this model, and the node opted
            # in — promote to the next model in the fallback chain and retry the
            # repair ladder there. Trigger is "schema repair exhausted", distinct
            # from the transport-error fallback in _complete_with_fallback.
            if (
                repair_metadata and repair_metadata.get("repaired") is False
                and repair_cfg.get("escalate")
            ):
                escalated = await self._escalate_repair(
                    messages, kwargs, output_schema, repair_attempts, task, spent,
                )
                if escalated is not None:
                    content, repair_metadata = escalated

        cost_record = self._accumulate_cost(spent.responses, task, spent.model)
        _check_not_empty(content, spent.responses[-1], cost_record, tool_calls)

        metadata: dict[str, Any] = dict(repair_metadata or {})
        metadata["requested_model"] = self._model
        metadata["actual_model"] = spent.model
        if fallback_events:
            metadata["fallbacks"] = fallback_events
        if tool_calls:
            metadata["tool_calls"] = tool_calls  # -> ExecutionRecord.tool_calls (#155)

        artifact = self._reply_artifact(task, input_artifacts, content, metadata)
        return ExecutionResult(artifacts=[artifact], cost=cost_record)

    async def _complete_with_fallback(
        self, kwargs: dict[str, Any], task: TaskNode,
    ) -> tuple[Any, str, list[dict[str, str]]]:
        """Try the primary model then each fallback, on infrastructure errors.

        Returns (response, actual_model, fallback_events). Fallback is triggered
        only by transport/availability failures (rate limit, 5xx, timeout,
        model-not-found, auth) — never by a model that answered but poorly (that
        is auto-repair's job, #65). ``BINEX_NO_FALLBACK`` disables the chain so
        benchmarks aren't silently contaminated.
        """
        import os

        fallbacks: list[str] = (
            [] if os.environ.get("BINEX_NO_FALLBACK")
            else list(task.config.get("fallbacks") or [])
        )
        models = [self._model, *fallbacks]
        events: list[dict[str, str]] = []
        last_exc: Exception | None = None

        for i, model in enumerate(models):
            self._switch_model(kwargs, model, task.config)
            try:
                return await self._completion_with_retry(**kwargs), model, events
            except Exception as exc:
                reason = _fallback_reason(exc)
                has_next = i + 1 < len(models)
                if has_next and reason is not None:
                    nxt = models[i + 1]
                    events.append({"from": model, "to": nxt, "reason": reason})
                    warn = f"Model fallback: {model} → {nxt} ({reason})"
                    if reason == "auth_error":
                        warn += " — WARNING: auth failure, trying a different provider"
                    logger.warning(warn)
                    last_exc = exc
                    continue
                raise
        # Unreachable: the last model always either returns or re-raises above.
        raise last_exc if last_exc is not None else RuntimeError("no models to try")

    @staticmethod
    async def _completion_with_retry(**kwargs: Any) -> Any:
        """Call litellm.acompletion, retrying transient failures with backoff.

        This is the only retry: the SDK client's own is switched off (#172).
        """
        kwargs = {**kwargs, **no_sdk_retry(kwargs["model"], kwargs.get("api_base"))}
        return await call_with_retry(
            lambda: litellm.acompletion(**kwargs),
            attempts=MAX_RETRIES, backoff=RETRY_BACKOFF,
        )

    def _build_prompt(self, task: TaskNode, input_artifacts: list[Artifact]) -> str:
        if self._prompt_template:
            return self._prompt_template

        parts: list[str] = []
        for key, value in literal_inputs(task).items():
            parts.append(f"{key}: {value}")
        for art in input_artifacts:
            if _is_binary(art):
                # Binaries are routed by _build_user_content; a descriptor stands
                # in here so text-only prompt building stays correct.
                from binex.artifacts.binary import binary_descriptor
                parts.append(
                    "\n" + binary_descriptor(art.content, art.lineage.produced_by)
                )
            elif art.type == "feedback":
                parts.append(
                    f"\nYour previous output was rejected. "
                    f"Please revise based on this feedback:\n{art.content}"
                )
            else:
                parts.append(f"\nInput ({_input_label(task, art)}):\n{art.content}")
        return "\n".join(parts) if parts else "No input provided."

    def _build_user_content(
        self, task: TaskNode, input_artifacts: list[Artifact],
    ) -> str | list[dict[str, Any]]:
        """Build the user message content, routing binaries by mime type (#76).

        Images go into the message as image parts when the model supports vision
        (LiteLLM multimodal); otherwise (and for audio/video) a textual descriptor
        goes into the prompt so the payload still travels the DAG intact.
        """
        text = self._build_prompt(task, input_artifacts)
        image_parts: list[dict[str, Any]] = []

        has_image = any(
            _is_binary(a) and str(a.content.get("mime", "")).startswith("image/")
            for a in input_artifacts
        )
        vision = self._model_supports_vision()
        if has_image and not vision:
            logger.warning(
                "node '%s' receives an image but model '%s' lacks vision — "
                "passing it as a textual descriptor instead.",
                task.node_id, self._model,
            )

        if vision:
            from binex.artifacts.binary import to_data_uri
            for art in input_artifacts:
                env = art.content if _is_binary(art) else None
                if env and str(env.get("mime", "")).startswith("image/"):
                    try:
                        image_parts.append({
                            "type": "image_url",
                            "image_url": {"url": to_data_uri(env)},
                        })
                    except Exception as exc:  # noqa: BLE001 — fall back to descriptor
                        logger.warning("could not attach image artifact: %s", exc)

        if not image_parts:
            return text
        return [{"type": "text", "text": text}, *image_parts]

    def _model_supports_vision(self) -> bool:
        try:
            import litellm

            from binex.llm_runtime import quiet_litellm
            quiet_litellm()

            return bool(litellm.supports_vision(self._model))
        except Exception:
            return False

    async def cancel(self, task_id: str) -> None:
        pass

    async def health(self) -> AgentHealth:
        return AgentHealth.ALIVE
