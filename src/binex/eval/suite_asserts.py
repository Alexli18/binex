"""Assert engine — evaluate asserts against run artifacts."""

from __future__ import annotations

import json
from typing import Any

from binex.eval import checks
from binex.eval.judge import apply_truncation, clip_for_judge, resolve_judge_max_chars
from binex.eval.judge_ledger import JudgeLedger, judge_task_id
from binex.eval.models import AssertResult, EvalAssert, EvalCase
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore


async def evaluate_asserts(
    case: EvalCase,
    run_id: str,
    exec_store: ExecutionStore,
    art_store: ArtifactStore,
    *,
    ledger: JudgeLedger | None = None,
) -> list[AssertResult]:
    """Evaluate all asserts for a case against the run's artifacts.

    With a ``ledger`` (#147), ``llm_judge`` calls are checked against the run's
    budget and their spend is recorded in the run.
    """
    records = await exec_store.list_records(run_id)
    record_by_node = {r.task_id: r for r in records}

    terminal_nodes = _find_terminal_nodes(records)

    results: list[AssertResult] = []
    for idx, assert_def in enumerate(case.asserts):
        result = await _evaluate_one(
            idx, assert_def, run_id, record_by_node, terminal_nodes, art_store, ledger,
        )
        results.append(result)
    return results


def _find_terminal_nodes(records: list[Any]) -> list[str]:
    """Nodes that are not a parent of any other node."""
    all_ids = {r.task_id for r in records}
    parent_ids = {r.parent_task_id for r in records if r.parent_task_id}
    terminals = all_ids - parent_ids
    return list(terminals) if terminals else list(all_ids)


async def _get_content_for_node(
    node_id: str,
    run_id: str,
    record_by_node: dict[str, Any],
    art_store: ArtifactStore,
) -> str | None:
    """Get concatenated output artifact content for a node."""
    record = record_by_node.get(node_id)
    if record is None:
        return None
    parts: list[str] = []
    for art_id in record.output_artifact_refs:
        art = await art_store.get(art_id)
        if art is not None:
            # Shared renderer: a check must see the same text here as it would
            # as a per-node assertion.
            parts.append(checks.stringify(art.content))
    return "\n".join(parts) if parts else ""


async def _evaluate_one(
    idx: int,
    assert_def: EvalAssert,
    run_id: str,
    record_by_node: dict[str, Any],
    terminal_nodes: list[str],
    art_store: ArtifactStore,
    ledger: JudgeLedger | None = None,
) -> AssertResult:
    t = assert_def.type

    # Resolve target nodes
    if assert_def.node is not None:
        target_nodes = [assert_def.node]
    else:
        target_nodes = terminal_nodes

    # Gather content from target nodes
    contents: list[str] = []
    for node_id in target_nodes:
        content = await _get_content_for_node(node_id, run_id, record_by_node, art_store)
        if content is None:
            if assert_def.node is not None:
                return AssertResult(
                    assert_index=idx,
                    type=t,
                    status="error",
                    reason=f"Node '{node_id}' not found in run '{run_id}'",
                )
        else:
            contents.append(content)

    combined = "\n".join(contents)

    try:
        if t == "contains":
            ok = checks.check_contains(combined, assert_def.value)  # type: ignore[arg-type]
            return AssertResult(
                assert_index=idx, type=t,
                status="passed" if ok else "failed",
                reason="" if ok else f"'{assert_def.value}' not found in output",
            )

        if t == "not_contains":
            ok = checks.check_not_contains(combined, assert_def.value)  # type: ignore[arg-type]
            return AssertResult(
                assert_index=idx, type=t,
                status="passed" if ok else "failed",
                reason=(
                    "" if ok
                    else f"'{assert_def.value}' found in output (should not be present)"
                ),
            )

        if t == "regex":
            ok = checks.check_regex(combined, assert_def.pattern)  # type: ignore[arg-type]
            return AssertResult(
                assert_index=idx, type=t,
                status="passed" if ok else "failed",
                reason="" if ok else f"Pattern '{assert_def.pattern}' not found in output",
            )

        if t == "json_path":
            return _eval_json_path(idx, assert_def, combined)

        if t == "llm_judge":
            return await _eval_llm_judge(idx, assert_def, combined, ledger=ledger)

    except Exception as exc:
        return AssertResult(assert_index=idx, type=t, status="error", reason=str(exc))

    return AssertResult(assert_index=idx, type=t, status="error", reason=f"Unknown type '{t}'")


def _eval_json_path(idx: int, assert_def: EvalAssert, content: str) -> AssertResult:
    from jsonpath_ng.ext.parser import parse as jp_parse

    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return AssertResult(
            assert_index=idx, type="json_path", status="error",
            reason="Content is not valid JSON",
        )

    try:
        expr = jp_parse(assert_def.path)  # type: ignore[arg-type]
    except Exception as exc:
        return AssertResult(
            assert_index=idx, type="json_path", status="error",
            reason=f"Invalid JSONPath '{assert_def.path}': {exc}",
        )

    matches = expr.find(data)
    has_match = bool(matches)

    if assert_def.exists:
        ok = has_match
        reason = "" if ok else f"Path '{assert_def.path}' yielded no matches"
    else:
        ok = not has_match
        reason = "" if ok else f"Path '{assert_def.path}' matched (expected no match)"

    return AssertResult(
        assert_index=idx, type="json_path",
        status="passed" if ok else "failed",
        reason=reason,
    )


class JudgeSkippedError(RuntimeError):
    """The judge was not called: the call would exceed the workflow budget."""


async def _call_llm_judge(
    content: str,
    prompt: str,
    model: str,
    *,
    ledger: JudgeLedger | None = None,
    task_id: str = "judge",
) -> dict[str, Any]:
    """Call litellm for an llm_judge assert and return the parsed JSON object.

    The reply goes through the shared ``repair_json_text`` (strips a Markdown
    fence, trailing commas). The type of ``pass`` is checked by the caller.
    """
    import litellm

    from binex.llm_runtime import quiet_litellm
    from binex.runtime.json_repair import repair_json_text
    quiet_litellm()

    system = (
        "You are an AI output evaluator. Respond ONLY with valid JSON: "
        '{"pass": true/false, "reason": "brief explanation"}. '
        "Do not include any other text."
    )
    user_msg = f"Output to evaluate:\n{content}\n\nEvaluation instruction:\n{prompt}"

    reservation = await ledger.reserve(model, system + user_msg) if ledger else None
    if reservation is not None and not reservation.allowed:
        raise JudgeSkippedError(reservation.reason)
    response = None
    try:
        response = await litellm.acompletion(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_msg},
            ],
            temperature=0,
        )
    finally:
        if ledger is not None and reservation is not None:
            await ledger.settle(reservation, task_id=task_id, model=model, response=response)
    raw = response.choices[0].message.content or ""
    repaired = repair_json_text(raw)
    if repaired is None:
        raise ValueError(f"judge reply is not JSON: {raw[:120]!r}")
    verdict = json.loads(repaired)
    if not isinstance(verdict, dict):
        raise ValueError(f"judge returned {type(verdict).__name__}, expected a JSON object")
    return verdict


async def _eval_llm_judge(
    idx: int, assert_def: EvalAssert, content: str, *, ledger: JudgeLedger | None = None,
) -> AssertResult:
    try:
        clip = clip_for_judge(content, resolve_judge_max_chars(assert_def.max_chars))
        verdict = await _call_llm_judge(
            clip.text, assert_def.prompt, assert_def.model,  # type: ignore[arg-type]
            ledger=ledger, task_id=judge_task_id(assert_def.node or "terminal"),
        )
        passed = verdict.get("pass")
        # Only a JSON boolean is a verdict: bool("false") is True (#144).
        if not isinstance(passed, bool):
            return AssertResult(
                assert_index=idx, type="llm_judge", status="error",
                reason=f'judge returned non-boolean "pass": {passed!r}',
            )
        raw_reason = verdict.get("reason", "")
        reason = raw_reason if isinstance(raw_reason, str) else str(raw_reason)
        # A PASS on output the judge only partly saw is not a pass (#146).
        status, reason = apply_truncation(
            "passed" if passed else "failed", reason, clip, "max_chars",
        )
        return AssertResult(
            assert_index=idx, type="llm_judge", status=status, reason=reason,
        )
    except Exception as exc:
        return AssertResult(
            assert_index=idx, type="llm_judge", status="error",
            reason=str(exc),
        )
