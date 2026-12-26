"""`python://` tools of several projects in one process (#268)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from binex.tools import load_python_tool


@pytest.fixture(autouse=True)
def _clean() -> object:
    before = dict(sys.modules)
    yield None
    for name in set(sys.modules) - set(before):
        if name.startswith("pmod_"):
            del sys.modules[name]


def _project(root: Path, name: str) -> str:
    folder = root / name
    (folder / "pmod_pkg").mkdir(parents=True)
    (folder / "pmod_helper.py").write_text(f"NAME = '{name}'\ncalls = []\n")
    (folder / "pmod_tools.py").write_text(
        "import pmod_helper\n\ndef who() -> str:\n"
        "    pmod_helper.calls.append(1)\n"
        "    return f'{pmod_helper.NAME} {len(pmod_helper.calls)}'\n"
        "\ndef late() -> str:\n    import pmod_helper as again\n    return again.NAME\n",
    )
    (folder / "pmod_pkg" / "deep.py").write_text(f"def who() -> str:\n    return '{name}'\n")
    return str(folder)


def _call(folder: str, tool: str = "pmod_tools.who") -> object:
    function = load_python_tool(f"python://{tool}", workflow_dir=folder).callable
    assert function is not None
    return function()


def test_each_project_has_its_own_modules_and_keeps_their_state(tmp_path: Path) -> None:
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    assert [_call(a), _call(b), _call(a), _call(b)] == ["a 1", "b 1", "a 2", "b 2"]
    assert [_call(a, "pmod_pkg.deep.who"), _call(b, "pmod_pkg.deep.who")] == ["a", "b"]
    assert [_call(a, "pmod_tools.late"), _call(b, "pmod_tools.late")] == ["a", "b"]


def test_an_edited_file_is_read_again(tmp_path: Path) -> None:
    a = _project(tmp_path, "a")
    assert _call(a) == "a 1"
    # The same size within the same second: a .pyc would still count as fresh
    (tmp_path / "a" / "pmod_helper.py").write_text("NAME = 'x'\ncalls = []\n")
    assert _call(a) == "x 1"


def test_modules_of_an_environment_in_the_project_are_not_the_projects(tmp_path: Path) -> None:
    """Importing numpy a second time breaks it, for example."""
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    site = tmp_path / "a" / ".venv" / "site-packages"
    site.mkdir(parents=True)
    (site / "pmod_library.py").write_text("")
    sys.path.append(str(site))
    try:
        (tmp_path / "a" / "pmod_tools.py").write_text(
            "import pmod_library\n\ndef who():\n    return 'a'\n",
        )
        assert _call(a) == "a"
        library = sys.modules["pmod_library"]
        _call(b)
        assert sys.modules["pmod_library"] is library
    finally:
        sys.path.remove(str(site))
