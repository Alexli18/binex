"""Keep litellm off Binex's stdout.

For a model missing from its price map, or an unknown provider, litellm prints
"Provider List: https://docs.litellm.ai/docs/providers" to *stdout* unless
``litellm.suppress_debug_info`` is set. That broke `binex run --json` and
`eval run --json`, and would corrupt `binex mcp serve`, whose stdout is the
JSON-RPC channel.

Every module that imports litellm calls :func:`quiet_litellm` right after (a
test enforces it). litellm is imported lazily to keep CLI startup fast, so this
module must not import it at the top either.
"""

from __future__ import annotations

import sys


def quiet_litellm() -> None:
    """Set ``litellm.suppress_debug_info``; a no-op if litellm is not loaded."""
    module = sys.modules.get("litellm")
    if module is not None:
        setattr(module, "suppress_debug_info", True)  # noqa: B010 — ModuleType has no typed attr


__all__ = ["quiet_litellm"]
