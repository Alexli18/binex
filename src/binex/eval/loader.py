"""Suite loader — loads and validates an eval YAML file into EvalSuite."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any, get_args

import yaml
from pydantic import ValidationError

from binex.eval.models import EvalAssert, EvalSuite


def load_suite(path: str | Path) -> EvalSuite:
    """Load and validate an eval suite YAML file.

    Path fields inside the suite are resolved relative to the suite file's
    directory, mirroring the convention in workflow_spec/loader.py.
    """
    path = Path(path)

    try:
        raw = path.read_text()
    except FileNotFoundError:
        raise

    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"YAML parse error in '{path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Eval suite '{path}' must be a YAML mapping")

    # Enforce required top-level keys with actionable messages
    for key in ("name", "workflow", "cases"):
        if key not in data:
            raise ValueError(f"Eval suite missing required field '{key}'")

    # Resolve workflow path relative to suite directory
    workflow_raw = data["workflow"]
    if not isinstance(workflow_raw, str):
        raise ValueError("Eval suite field 'workflow' must be the path of a workflow file")
    workflow_path = Path(workflow_raw)
    if not workflow_path.is_absolute():
        workflow_path = path.parent / workflow_path
    if not workflow_path.exists():
        raise ValueError(f"Workflow not found: {workflow_path}")
    data["workflow"] = str(workflow_path)
    data["suite_dir"] = str(path.parent.resolve())

    # Strip and warn about baseline_run_id in cases (ignored field)
    cases = data.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Eval suite field 'cases' must be a list")
    for case in cases:
        if isinstance(case, dict) and "baseline_run_id" in case:
            warnings.warn(
                f"'baseline_run_id' in case '{case.get('id', '?')}' is ignored "
                "(baselines are stored in SQLite via `binex eval bless`)",
                UserWarning,
                stacklevel=2,
            )
            del case["baseline_run_id"]

    # Convert unknown assert types to a clearer error before Pydantic sees them
    _check_assert_types(cases)

    try:
        suite = EvalSuite(**data)
    except ValidationError as exc:
        # Translate Pydantic errors into contract-specified messages
        raise ValueError(format_validation_error(exc)) from exc

    return suite


def _check_assert_types(cases: list[Any]) -> None:
    """Raise a clear error for unknown assert types before Pydantic validation."""
    # Single source of truth: the EvalAssert.type Literal (a hand-kept list here
    # rejected the #155 types the model already accepted).
    valid_types = set(get_args(EvalAssert.model_fields["type"].annotation))
    for case in cases:
        if not isinstance(case, dict):
            continue
        asserts = case.get("asserts") or []
        if not isinstance(asserts, list):
            raise ValueError(f"'asserts' of case '{case.get('id', '?')}' must be a list")
        for assert_dict in asserts:
            if not isinstance(assert_dict, dict):
                continue
            t = assert_dict.get("type")
            if t is not None and (not isinstance(t, str) or t not in valid_types):
                raise ValueError(
                    f"Unknown assert type '{t}' "
                    f"(expected: {', '.join(sorted(valid_types))})"
                )


def format_validation_error(exc: ValidationError) -> str:
    """Map Pydantic validation errors to contract-specified message shapes."""
    errors = exc.errors()
    if not errors:
        return str(exc)

    first = errors[0]
    loc = first.get("loc", ())
    msg = first.get("msg", "")

    # Handle "at least one case"
    if "at least one case" in msg:
        return msg

    # Duplicate case id (passed through from field_validator)
    if "Duplicate case id" in msg:
        return msg

    # Assert type-level errors — extract assert index if present
    if "requires" in msg and loc:
        return msg.replace("Value error, ", "")

    # Threshold range errors
    if "min_similarity" in msg or "max_cost_delta" in msg or "max_latency_delta_ms" in msg:
        return msg.replace("Value error, ", "")

    # Fallback. A built-in check ("Input should be greater than or equal to 0")
    # does not name the field, so prefix its location: cases.0.asserts.1.min_calls
    if not msg.startswith("Value error, ") and loc:
        return f"{'.'.join(str(part) for part in loc)}: {msg}"
    return msg.replace("Value error, ", "")
