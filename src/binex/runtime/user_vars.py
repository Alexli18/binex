"""Recover a run's ``${user.*}`` values from its workflow snapshot (#183).

Variables are substituted when a workflow is loaded and are not stored on their
own. Replay and resume load the file again, so without this the re-executed
nodes would send the literal ``${user.topic}`` to the model. The snapshot of the
original run holds the same strings with the values in place.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

from binex.models.workflow import WorkflowSpec

_VAR = re.compile(r"\$\{user\.([^}]+)\}")


class MissingVariablesError(ValueError):
    """A node to execute uses a variable whose original value is not known."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        flags = " ".join(f"--var {name}=..." for name in names)
        super().__init__(
            f"Unknown value of workflow variable(s): {', '.join(names)}. The text "
            "around them changed since the original run, or that run has no "
            f"stored workflow snapshot. Pass the values on the command line: {flags}"
        )


def used_variables(data: Any) -> list[str]:
    """Names of the ``${user.*}`` variables in parsed workflow data, in order."""
    if isinstance(data, str):
        found = _VAR.findall(data)
    elif isinstance(data, dict):
        found = [name for value in data.values() for name in used_variables(value)]
    elif isinstance(data, list):
        found = [name for value in data for name in used_variables(value)]
    else:
        found = []
    return list(dict.fromkeys(found))


def substitute_text(text: str, variables: dict[str, str]) -> str:
    """Replace the known ``${user.*}`` in *text*; unknown ones stay."""
    return _VAR.sub(lambda m: variables.get(m.group(1), m.group(0)), text)


def _child(stored: Any, key: Any) -> Any:
    if isinstance(stored, dict):
        return stored.get(key)
    if isinstance(stored, list) and isinstance(key, int) and key < len(stored):
        return stored[key]
    return None


def _open_strings(current: Any, stored: Any) -> Iterator[tuple[str, Any]]:
    """(string with a variable, the same field in the snapshot) pairs.

    A string that is identical in the snapshot went to the original run as it
    is (no value was given, or it comes from a prompt file, where variables are
    not substituted), so it is not one of them.
    """
    if isinstance(current, str):
        if current != stored and _VAR.search(current):
            yield current, stored
    elif isinstance(current, dict):
        for key, value in current.items():
            yield from _open_strings(value, _child(stored, key))
    elif isinstance(current, list):
        for i, value in enumerate(current):
            yield from _open_strings(value, _child(stored, i))


def _fill(current: Any, stored: Any, variables: dict[str, str]) -> Any:
    if isinstance(current, str):
        return current if current == stored else substitute_text(current, variables)
    if isinstance(current, dict):
        return {k: _fill(v, _child(stored, k), variables) for k, v in current.items()}
    if isinstance(current, list):
        return [_fill(v, _child(stored, i), variables) for i, v in enumerate(current)]
    return current


def _solve(template: str, value: str) -> tuple[str, str] | None:
    """The one variable of *template* and its value, if *value* fits around it."""
    found = list(_VAR.finditer(template))
    if len(found) != 1:
        return None
    before, after = template[:found[0].start()], template[found[0].end():]
    if len(value) < len(before) + len(after):
        return None
    if not (value.startswith(before) and value.endswith(after)):
        return None
    return found[0].group(1), value[len(before):len(value) - len(after)]


def recover_user_vars(
    current: dict[str, Any], stored: dict[str, Any],
    known: dict[str, str] | None = None,
) -> dict[str, str]:
    """Values of the variables used in *current*, read from the *stored* fields.

    Strings with several variables are solved as the others become known. A
    variable whose fields give different values is left out: some of the text
    was edited since the run, and there is no telling which.
    """
    pairs = [(t, s) for t, s in _open_strings(current, stored) if isinstance(s, str)]
    values = dict(known or {})
    ambiguous: set[str] = set()
    while True:
        candidates: dict[str, set[str]] = {}
        for template, value in pairs:
            solved = _solve(substitute_text(template, values), value)
            if solved is not None:
                candidates.setdefault(solved[0], set()).add(solved[1])
        ambiguous |= {name for name, found in candidates.items() if len(found) > 1}
        new = {n: next(iter(f)) for n, f in candidates.items() if n not in ambiguous}
        if not new:
            return values
        values |= new


def restore_user_vars(
    spec: WorkflowSpec, stored: WorkflowSpec | None,
    known: dict[str, str] | None = None,
) -> tuple[WorkflowSpec, dict[str, str]]:
    """*spec* with the original run's values in place, and those values.

    *known* values (given by the user) win over recovered ones.
    """
    current = spec.model_dump(exclude={"source_path"})
    before = stored.model_dump() if stored is not None else {}
    values = recover_user_vars(current, before, known)
    if not values or next(_open_strings(current, before), None) is None:
        return spec, values
    restored = WorkflowSpec(**_fill(current, before, values))
    restored.source_path = spec.source_path
    return restored, values


def check_no_missing_vars(
    spec: WorkflowSpec, stored: WorkflowSpec | None, node_ids: Iterable[str],
) -> None:
    """Raise if one of *node_ids* would run with a literal ``${user.*}`` that the
    original run did not have."""
    missing: set[str] = set()
    for node_id in node_ids:
        before = stored.nodes.get(node_id) if stored is not None else None
        for text, _ in _open_strings(
            spec.nodes[node_id].model_dump(), before.model_dump() if before else None,
        ):
            missing |= set(_VAR.findall(text))
    if missing:
        raise MissingVariablesError(sorted(missing))
