"""Syntax of ``${node.output}`` references in conditions.

A node id may contain dots: the steps of a pattern are ``review.draft``,
``review.refine``. The output is what follows the last one.
"""

from __future__ import annotations

import re

WHEN_RE = re.compile(r"^\$\{([\w-]+(?:\.[\w-]+)*)\.([\w-]+)\}\s*(==|!=)\s*(.+)$")
WHEN_LITERALS = {"true": True, "false": False}  # back-edges only

__all__ = ["WHEN_LITERALS", "WHEN_RE"]
