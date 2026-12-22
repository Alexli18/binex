"""Application settings for Binex, configurable via environment variables."""

from __future__ import annotations

import os

# Read by earlier versions, but never applied to anything (#217).
_NEVER_APPLIED = {
    "BINEX_DEFAULT_DEADLINE_MS": "set 'deadline_ms' under 'defaults' in the workflow",
    "BINEX_DEFAULT_MAX_RETRIES": "set 'retry_policy' under 'defaults' in the workflow",
    "BINEX_DEFAULT_BACKOFF": "set 'retry_policy' under 'defaults' in the workflow",
    "BINEX_REGISTRY_URL": "runs do not use a registry",
}


def ineffective_variables() -> list[str]:
    """One warning per variable that is set but has no effect."""
    return [
        f"{name} has no effect: {hint}."
        for name, hint in _NEVER_APPLIED.items() if name in os.environ
    ]


class Settings:
    """Binex runtime settings, configurable via BINEX_* env vars."""

    def __init__(self) -> None:
        self.store_path: str = os.environ.get("BINEX_STORE_PATH", ".binex")
        self.max_concurrency: int = int(
            os.environ.get("BINEX_MAX_CONCURRENCY", "8")
        )
        self.cao_server_url: str = os.environ.get(
            "BINEX_CAO_SERVER_URL", "http://localhost:9889"
        )
        self.cao_agent_store_dir: str = os.environ.get(
            "BINEX_CAO_AGENT_STORE",
            self._detect_cao_agent_dir(),
        )

    @staticmethod
    def _detect_cao_agent_dir() -> str:
        """Auto-detect CAO agent profile directory.

        CAO uses ``agent-context`` in newer versions, ``agent-store``
        in older ones.  Return whichever exists, preferring the newer path.
        """
        base = os.path.expanduser("~/.aws/cli-agent-orchestrator")
        for name in ("agent-context", "agent-store"):
            candidate = os.path.join(base, name)
            if os.path.isdir(candidate):
                return candidate
        return os.path.join(base, "agent-store")  # fallback

    @property
    def artifacts_dir(self) -> str:
        return f"{self.store_path}/artifacts"

    @property
    def db_path(self) -> str:
        return f"{self.store_path}/binex.db"


__all__ = ["Settings", "ineffective_variables"]
