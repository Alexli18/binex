"""Shared content comparison utilities for trace analysis.

Two comparison modes:

* **Structured** — when both sides are mappings/sequences (the usual shape of
  ``Artifact.content``), they are compared field by field. Reordering keys is
  not a change; flipping a value is, and the changed path is reported.
* **Text** — anything else falls back to :func:`content_similarity`, a
  character-level ratio.

The distinction matters because a character-level ratio is close to orthogonal
to "did the meaning change" on structured data, and anti-correlated on the
high-stakes cases: rewording moves many characters while preserving meaning,
whereas ``"approved" -> "rejected"`` moves few characters and inverts it. On the
old ``str(dict)`` path a reordered mapping scored 0.636 (flagged as a
divergence) while a flipped verdict scored 0.915 (passed as a match).
"""
from __future__ import annotations

import difflib
import os.path
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from binex.models.artifact import Artifact


@dataclass(frozen=True)
class FieldChange:
    """One differing leaf between two structured contents."""

    path: str
    before: Any
    after: Any
    kind: str  # "changed" | "added" | "removed"

    def render(self) -> str:
        """One-line human-readable form, e.g. ``decision: approved -> rejected``."""
        if self.kind == "added":
            return f"{self.path}: (absent) -> {self.after!r}"
        if self.kind == "removed":
            return f"{self.path}: {self.before!r} -> (absent)"
        return f"{self.path}: {self.before!r} -> {self.after!r}"


_MISSING = object()


def is_structured(content: Any) -> bool:
    """True if *content* carries structure worth comparing field-wise."""
    return isinstance(content, dict | list)


def flatten(content: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested mappings/sequences to ``{leaf_path: value}``.

    Empty containers are kept as leaves so that ``{"tags": []}`` and
    ``{"tags": ["x"]}`` compare as different rather than both vanishing.
    """
    if isinstance(content, dict) and content:
        out: dict[str, Any] = {}
        for key, value in content.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.update(flatten(value, path))
        return out
    if isinstance(content, list) and content:
        out = {}
        for index, value in enumerate(content):
            out.update(flatten(value, f"{prefix}[{index}]"))
        return out
    return {prefix: content}


def compare_structured(a: Any, b: Any) -> tuple[float, list[FieldChange]]:
    """Compare two structured contents field by field.

    Returns ``(similarity, changes)`` where similarity is the fraction of leaf
    paths (union of both sides) that are unchanged, so key order never matters
    and every differing field is named.
    """
    flat_a, flat_b = flatten(a), flatten(b)
    paths = sorted(set(flat_a) | set(flat_b))
    if not paths:
        return 1.0, []

    changes: list[FieldChange] = []
    for path in paths:
        before = flat_a.get(path, _MISSING)
        after = flat_b.get(path, _MISSING)
        if before is _MISSING:
            changes.append(FieldChange(path, None, after, "added"))
        elif after is _MISSING:
            changes.append(FieldChange(path, before, None, "removed"))
        elif before != after:
            changes.append(FieldChange(path, before, after, "changed"))

    similarity = (len(paths) - len(changes)) / len(paths)
    return similarity, changes


def compare_contents(a: Any, b: Any) -> tuple[float, list[FieldChange] | None]:
    """Compare two artifact contents, structurally when possible.

    Returns ``(similarity, changes)``. ``changes is None`` means the comparison
    fell back to the character-level ratio — the caller has no field-level
    detail to show.
    """
    if a is None and b is None:
        return 1.0, None
    if is_structured(a) and is_structured(b):
        return compare_structured(a, b)
    if not isinstance(a, str) and not isinstance(b, str) and a is not None and b is not None:
        return float(a == b), None  # numbers and booleans are not a bit similar
    return content_similarity(stringify(a), stringify(b)), None


def stringify(content: Any) -> str | None:
    """Render content for text comparison and unified diffs."""
    if content is None:
        return None
    return content if isinstance(content, str) else str(content)


def get_artifact_content(artifacts: list[Artifact]) -> str | None:
    """Concatenated content of *artifacts* as text, or None if there is none."""
    parts = [str(art.content) for art in artifacts if art.content is not None]
    return "\n".join(parts) if parts else None


def get_artifact_contents(artifacts: list[Artifact]) -> Any:
    """Content of *artifacts* with its structure intact.

    A single artifact yields its content as-is; several yield a list, so a node
    that emits multiple artifacts is still compared element-wise. Returns None
    when there is no content.
    """
    contents = [art.content for art in artifacts if art.content is not None]
    if not contents:
        return None
    return contents[0] if len(contents) == 1 else contents


def content_similarity(a: str | None, b: str | None) -> float:
    """Compute similarity ratio between two strings (0.0 to 1.0).

    Handles None values: both None = 1.0, one None = 0.0. Only equal strings
    have a similarity of 1.0.
    """
    if a is None and b is None:
        return 1.0
    if a is None or b is None:
        return 0.0
    if a == b:
        return 1.0
    total = len(a) + len(b)
    return min(2 * _matching_chars(a, b), total - 1) / total


# Limits of the exact comparison: pairs of characters, pairs of equal words
_CHAR_PAIRS = 1_000_000
_PART_PAIRS = 200_000


def _matching_chars(a: str, b: str) -> int:
    """How many characters *a* and *b* have in common, in order.

    ``SequenceMatcher`` alone is no use on long texts: by default it ignores
    every character that is frequent, so a table without one of its 200 rows had a
    similarity of 0.007, and without that shortcut it takes minutes. So long texts
    are narrowed down to the parts that differ: by the common start and end, then
    by lines, then by words.
    """
    start = len(os.path.commonprefix([a, b]))
    a, b = a[start:], b[start:]
    end = len(os.path.commonprefix([a[::-1], b[::-1]]))
    a, b = a[:len(a) - end], b[:len(b) - end]
    return start + end + _matching_middle(a, b)


def _matching_middle(a: str, b: str) -> int:
    if len(a) * len(b) <= _CHAR_PAIRS:
        blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
        return sum(block.size for block in blocks)

    for pattern in (r".*\n|.+", r"\S+\s*|\s+"):
        parts_a, parts_b = re.findall(pattern, a), re.findall(pattern, b)
        count_a, count_b = Counter(parts_a), Counter(parts_b)
        if sum(n * count_b[part] for part, n in count_a.items()) > _PART_PAIRS:
            continue  # too repetitive to align in a reasonable time
        matching = 0
        replaced: list[tuple[str, str]] = []
        matcher = difflib.SequenceMatcher(None, parts_a, parts_b, autojunk=False)
        for tag, a1, a2, b1, b2 in matcher.get_opcodes():
            if tag == "equal":
                matching += sum(map(len, parts_a[a1:a2]))
            elif tag == "replace":
                replaced.append(("".join(parts_a[a1:a2]), "".join(parts_b[b1:b2])))
        if matching:
            return matching + sum(_matching_chars(x, y) for x, y in replaced)
    # By now the parts are words: count the sequences of three that both have
    seen_a, seen_b = (Counter(zip(p, p[1:], p[2:])) for p in (parts_a, parts_b))
    common = (seen_a & seen_b).total()
    longest = max(seen_a.total(), seen_b.total(), 1)
    return int(min(len(a), len(b)) * common / longest)


def round_similarity(similarity: float) -> float:
    """Four digits for display, but 1.0 only for contents that are the same."""
    rounded = round(similarity, 4)
    return 0.9999 if rounded == 1.0 and similarity < 1.0 else rounded
