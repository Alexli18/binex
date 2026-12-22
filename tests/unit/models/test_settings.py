"""Tests for Binex application settings."""

from __future__ import annotations

import os
from unittest.mock import patch

from binex.settings import Settings


class TestSettings:
    def test_default_values(self) -> None:
        s = Settings()
        assert s.store_path == ".binex"

    def test_env_override(self) -> None:
        env = {
            "BINEX_STORE_PATH": "/tmp/custom",
        }
        with patch.dict(os.environ, env, clear=False):
            s = Settings()
            assert s.store_path == "/tmp/custom"

    def test_artifacts_dir(self) -> None:
        s = Settings()
        assert s.artifacts_dir == ".binex/artifacts"

    def test_db_path(self) -> None:
        s = Settings()
        assert s.db_path == ".binex/binex.db"
