"""Assert engine — evaluate asserts against run artifacts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from binex.eval import checks
from binex.eval.judge import apply_truncation, clip_for_judge, resolve_judge_max_chars
from binex.eval.judge_call import call_judge
from binex.eval.judge_ledger import JudgeLedger, judge_task_id
from binex.eval.models import AssertResult, EvalAssert, EvalCase
from binex.models.judge_options import JudgeOptions
from binex.runtime.foreach import aggregator_node_id
from binex.stores.artifact_store import ArtifactStore
from binex.stores.execution_store import ExecutionStore
from binex.stores.run_artifacts import RunArtifacts
from binex.trace.debug_report import run_node_specs


async def evaluate_asserts(
    case: EvalCase,
    run_id: str,
    exec_store: ExecutionStore,
    art_store: ArtifactStore,
    *,
    ledger: JudgeLedger | None = None,
    cwd: str | None = None,
) -> list[AssertResult]:
    """Evaluate all asserts for a case against the run's artifacts.

    With a ``ledger`` (#147), ``llm_judge`` calls are checked against the run's
    budget and their spend is recorded in the run. ``command`` asserts run in
    ``cwd`` (the suite's directory).
    """
    records = await exec_store.list_records(run_id)
    record_by_node = {r.task_id: r for r in records}

    terminal_nodes = await _find_terminal_nodes(exec_store, run_id, records)

    artifacts = RunArtifacts(exec_store, art_store)
    results: list[AssertResult] = []
    for idx, assert_def in enumerate(case.asserts):
        if assert_def.type in ("tool_called", "tool_not_called"):
            results.append(_eval_tool(idx, assert_def, run_id, records))
            continue
        if assert_def.type == "command":
            results.append(await _eval_command(idx, assert_def, run_id, cwd))
            continue
        result = await _evaluate_one(
            idx, assert_def, run_id, record_by_node, terminal_nodes, artifacts, ledger,
        )
        results.append(result)
    return results


def _args_match(expected: dict[str, Any], actual: Any) -> bool:
    return isinstance(actual, dict) and all(
        k in actual and actual[k] == v for k, v in expected.items()
    )


def _eval_tool(
    idx: int, assert_def: EvalAssert, run_id: str, records: list[Any],
) -> AssertResult:
    """tool_called / tool_not_called against ExecutionRecord.tool_calls (#155).

    Without ``node`` every node of the run is searched: tools are usually
    called by intermediate nodes, not by the terminal ones content asserts use.

    A tool that ran in a discarded attempt was called, so ``tool_not_called``
    counts it; it did not lead to the output, so ``tool_called`` does not (#224).
    """
    t = assert_def.type
    if assert_def.node is not None:
        records = [r for r in records if r.task_id == assert_def.node]
        if not records:
            return AssertResult(
                assert_index=idx, type=t, status="error",
                reason=f"Node '{assert_def.node}' not found in run '{run_id}'",
            )
    named = [
        c for r in records for c in (r.tool_calls or []) if c.get("name") == assert_def.tool
    ]
    if t == "tool_not_called":
        ok = not named
        return AssertResult(
            assert_index=idx, type=t, status="passed" if ok else "failed",
            reason="" if ok else f"tool '{assert_def.tool}' was called {len(named)} time(s)",
        )
    final = [c for c in named if c.get("discarded_attempt") is None]
    matching = [
        c for c in final
        if (assert_def.args is None or _args_match(assert_def.args, c.get("arguments")))
        and (assert_def.result_contains is None
             or assert_def.result_contains in str(c.get("result", "")))
    ]
    qualifier = ""
    if assert_def.args is not None:
        qualifier += f" with args {assert_def.args}"
    if assert_def.result_contains is not None:
        qualifier += f" with result containing {assert_def.result_contains!r}"
    low = 1 if assert_def.min_calls is None else assert_def.min_calls
    count = len(matching)
    called = f"tool '{assert_def.tool}' was called {count} time(s){qualifier}"
    if len(named) > len(final):
        called += f" (not counting {len(named) - len(final)} in discarded attempts)"
    if count < low:
        return AssertResult(assert_index=idx, type=t, status="failed",
                            reason=f"{called}, expected at least {low}")
    if assert_def.max_calls is not None and count > assert_def.max_calls:
        return AssertResult(assert_index=idx, type=t, status="failed",
                            reason=f"{called}, expected at most {assert_def.max_calls}")
    return AssertResult(assert_index=idx, type=t, status="passed", reason="")


async def _eval_command(
    idx: int, assert_def: EvalAssert, run_id: str, cwd: str | None,
) -> AssertResult:
    """Run the suite author's check of the environment after the run (#155).

    Exit 0 passes (and ``stdout_contains`` must hold); any other exit fails; a
    timeout is an ``error``. The command gets BINEX_RUN_ID, and BINEX_WORKSPACE
    when the run had a workspace. It runs with the suite author's trust, like a
    workflow's shell_command tool.
    """
    import asyncio
    import os

    from binex.runtime.workspace import DEFAULT_BASE_DIR

    env = {**os.environ, "BINEX_RUN_ID": run_id}
    workspace = (Path(DEFAULT_BASE_DIR) / run_id).resolve()
    if workspace.is_dir():
        env["BINEX_WORKSPACE"] = str(workspace)
    else:
        env.pop("BINEX_WORKSPACE", None)

    proc = await asyncio.create_subprocess_shell(
        assert_def.run or "", cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=assert_def.timeout_s)
    except TimeoutError:
        return AssertResult(
            assert_index=idx, type="command", status="error",
            reason=f"command timed out after {assert_def.timeout_s:g}s",
        )
    finally:
        if proc.returncode is None:  # timed out or cancelled: never leave it running
            proc.kill()
            await proc.wait()
    stdout = out.decode(errors="replace")
    if proc.returncode != 0:
        tail = (err.decode(errors="replace") or stdout).strip()[-300:]
        return AssertResult(
            assert_index=idx, type="command", status="failed",
            reason=f"exit code {proc.returncode}" + (f": {tail}" if tail else ""),
        )
    if assert_def.stdout_contains is not None and assert_def.stdout_contains not in stdout:
        return AssertResult(
            assert_index=idx, type="command", status="failed",
            reason=f"{assert_def.stdout_contains!r} not in stdout",
        )
    return AssertResult(assert_index=idx, type="command", status="passed", reason="")


async def _find_terminal_nodes(
    store: ExecutionStore, run_id: str, records: list[Any],
) -> list[str]:
    """The nodes whose output is the result of the run: no other node uses it.

    From the stored workflow, in its order; for a run without one, from the
    artifacts that the nodes consumed.
    """
    run = await store.get_run(run_id)
    specs = await run_node_specs(store, run) if run is not None else {}
    if specs:
        used = {dep for node in specs.values() for dep in (node or {}).get("depends_on") or []}
        return [node_id for node_id in specs if node_id not in used]
    consumed = {ref for r in records for ref in r.input_artifact_refs}
    return list(dict.fromkeys(
        r.task_id for r in records if not consumed.intersection(r.output_artifact_refs)
    ))


async def _get_content_for_node(
    node_id: str,
    run_id: str,
    record_by_node: dict[str, Any],
    artifacts: RunArtifacts,
) -> str | None:
    """Get concatenated output artifact content for a node."""
    # A fan-out node has its result in the record of its aggregator
    record = record_by_node.get(aggregator_node_id(node_id)) or record_by_node.get(node_id)
    if record is None:
        return None
    # Shared renderer: a check must see the same text here as it would as a
    # per-node assertion.
    return "\n".join(checks.stringify(a.content) for a in await artifacts.outputs(record))


async def _evaluate_one(
    idx: int,
    assert_def: EvalAssert,
    run_id: str,
    record_by_node: dict[str, Any],
    terminal_nodes: list[str],
    artifacts: RunArtifacts,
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
        content = await _get_content_for_node(node_id, run_id, record_by_node, artifacts)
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
            result = _eval_json_path(idx, assert_def, combined)
            if result.status == "error" and len(contents) > 1:
                result.reason += (
                    f" (the outputs of {', '.join(target_nodes)} together; "
                    "choose one with `node`)"
                )
            return result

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


def _judge_system(verdict_last: bool) -> str:
    verdict, reason = '"verdict": "pass" | "fail" | "unknown"', '"reason": "brief explanation"'
    if verdict_last:
        shape = f"{{{reason}, {verdict}}}"
        order = "Write the reason first and derive the verdict from it. "
    else:
        shape, order = f"{{{verdict}, {reason}}}", ""
    return (
        f"You are an AI output evaluator. Respond ONLY with valid JSON: {shape}. {order}"
        'Use "unknown" when the output does not contain enough information to '
        "decide, instead of guessing. Do not include any other text."
    )


def _last_json_object(text: str) -> dict[str, Any] | None:
    """The JSON object a reply ends with, or None.

    For ``verdict: last``: a model may reason in prose, even quoting JSON,
    before its answer. Only a closing code fence may follow the object, so a
    verdict quoted in the reasoning is not taken for the answer.
    """
    body = re.sub(r"\s*```\s*$", "", text).rstrip()
    decoder = json.JSONDecoder()
    pos = 0
    while (start := body.find("{", pos)) != -1:
        try:
            value, end = decoder.raw_decode(body, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if end == len(body):
            return value if isinstance(value, dict) else None
        pos = end
    return None


async def _call_llm_judge(
    content: str,
    prompt: str,
    model: str,
    *,
    options: JudgeOptions | None = None,
    ledger: JudgeLedger | None = None,
    task_id: str = "judge",
) -> dict[str, Any]:
    """Call the model for an llm_judge assert and return the parsed JSON object.

    The reply goes through the shared ``repair_json_text`` (strips a Markdown
    fence, trailing commas). The type of ``pass`` is checked by the caller.
    """
    from binex.runtime.json_repair import repair_json_text

    verdict_last = options is not None and options.verdict == "last"
    raw = await call_judge(
        model, _judge_system(verdict_last),
        f"Output to evaluate:\n{content}\n\nEvaluation instruction:\n{prompt}",
        options=options, ledger=ledger, task_id=task_id,
    )
    if verdict_last:
        last = _last_json_object(raw)
        if last is None:
            raise ValueError(f"judge reply does not end with a JSON object: {raw[-120:]!r}")
        return last
    repaired = repair_json_text(raw)
    if repaired is None:
        raise ValueError(f"judge reply is not JSON: {raw[:120]!r}")
    verdict = json.loads(repaired)
    if not isinstance(verdict, dict):
        raise ValueError(f"judge returned {type(verdict).__name__}, expected a JSON object")
    return verdict


_VERDICTS = {"pass": "passed", "fail": "failed", "unknown": "unknown"}


def _verdict_status(verdict: dict[str, Any]) -> str:
    """Map a judge's JSON to "passed" / "failed" / "unknown", or "error: <why>".

    ``{"verdict": "pass" | "fail" | "unknown"}`` (#154), or the legacy
    ``{"pass": true | false}``. Only those exact values count: ``bool("false")``
    is True (#144), and a guess is worse than an error.
    """
    has_verdict, has_pass = "verdict" in verdict, "pass" in verdict
    if not has_verdict and not has_pass:
        return 'error: judge reply has neither "verdict" nor "pass"'
    legacy = verdict.get("pass")
    if has_pass and not isinstance(legacy, bool):
        return f'error: judge returned non-boolean "pass": {legacy!r}'
    if not has_verdict:
        return "passed" if legacy else "failed"
    raw = verdict["verdict"]
    status = _VERDICTS.get(raw.strip().lower()) if isinstance(raw, str) else None
    if status is None:
        return f'error: judge returned invalid "verdict": {raw!r}'
    if has_pass and status != ("passed" if legacy else "failed"):
        return f'error: judge "verdict" {raw!r} contradicts "pass": {legacy!r}'
    return status


async def run_llm_judge(
    assert_def: EvalAssert, content: str, *, ledger: JudgeLedger | None = None,
) -> AssertResult:
    """Judge ``content`` with an ``llm_judge`` assert, exactly as a suite does.

    Public entry for callers outside the suite runner (judge calibration, #152).
    """
    return await _eval_llm_judge(0, assert_def, content, ledger=ledger)


async def _eval_llm_judge(
    idx: int, assert_def: EvalAssert, content: str, *, ledger: JudgeLedger | None = None,
) -> AssertResult:
    try:
        clip = clip_for_judge(content, resolve_judge_max_chars(assert_def.max_chars))
        verdict = await _call_llm_judge(
            clip.text, assert_def.prompt, assert_def.model,  # type: ignore[arg-type]
            options=assert_def.options, ledger=ledger,
            task_id=judge_task_id(assert_def.node or "terminal"),
        )
        judged = _verdict_status(verdict)
        if judged.startswith("error: "):
            return AssertResult(
                assert_index=idx, type="llm_judge", status="error",
                reason=judged[len("error: "):],
            )
        raw_reason = verdict.get("reason", "")
        reason = raw_reason if isinstance(raw_reason, str) else str(raw_reason)
        # A PASS on output the judge only partly saw is not a pass (#146).
        status, reason = apply_truncation(
            judged, reason, clip, "max_chars",  # type: ignore[arg-type]
        )
        return AssertResult(
            assert_index=idx, type="llm_judge", status=status, reason=reason,
        )
    except Exception as exc:
        return AssertResult(
            assert_index=idx, type="llm_judge", status="error",
            reason=str(exc),
        )
