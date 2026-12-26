"""The images build the package from the files their Dockerfile copies."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.webui"])
def test_dockerfile_copies_the_readme_the_build_needs(name: str) -> None:
    readme = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["readme"]
    copies = [
        line.split() for line in (ROOT / "docker" / name).read_text().splitlines()
        if line.startswith("COPY pyproject.toml")
    ]
    assert copies and all(readme in line for line in copies)
