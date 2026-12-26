"""Modules of ``python://`` tools, which live next to their workflow (#268).

One process runs workflows of several projects (UI, MCP server, scheduler), and
each may have its own ``mytools.py``. Python keeps one module per name, so the
modules of a project are in ``sys.modules`` only until a tool of another project
is loaded; then they are set aside, with their state, and put back when needed.
A project whose files have changed is imported anew.
"""

from __future__ import annotations

import importlib
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

Stamp = tuple[int, int]


@dataclass(frozen=True)
class _Loaded:
    module: ModuleType
    stamp: Stamp | None  # of its file; None for a folder without __init__.py


_lock = threading.RLock()
_projects: dict[str, dict[str, _Loaded]] = {}
_active: str | None = None


def _stamp(module: ModuleType) -> Stamp | None:
    file = getattr(module, "__file__", None)
    if not file:
        return None
    try:
        stat = Path(file).stat()
    except OSError:
        return (0, 0)  # deleted
    return stat.st_mtime_ns, stat.st_size


def _belongs_to(name: str, module: ModuleType, root: Path) -> bool:
    """Whether *module* was found directly in *root*: not in a virtual
    environment below it, for example."""
    if name.partition(".")[0] == "binex":
        return False
    path = root.joinpath(*name.split("."))
    file = getattr(module, "__file__", None)
    if file:
        return Path(file) in (path.with_name(path.name + ".py"), path / "__init__.py")
    return str(path) in list(getattr(module, "__path__", []))


def _activate(root: str) -> None:
    global _active
    if _active is not None and _active != root:
        for name, loaded in _projects.get(_active, {}).items():
            if sys.modules.get(name) is loaded.module:
                del sys.modules[name]
    mine = _projects.setdefault(root, {})
    if any(_stamp(entry.module) != entry.stamp for entry in mine.values()):
        for name, loaded in mine.items():
            if sys.modules.get(name) is loaded.module:
                del sys.modules[name]
        mine.clear()
    for name, loaded in mine.items():
        sys.modules.setdefault(name, loaded.module)
    _active = root


def import_project_module(name: str, project_dir: str) -> ModuleType:
    """Import *name* as a workflow in *project_dir* sees it."""
    root = Path(project_dir).resolve()
    with _lock:
        _activate(str(root))
        before = set(sys.modules)
        write_bytecode = sys.dont_write_bytecode
        # A .pyc is checked by whole seconds, so a quick second edit could be missed
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(root))
        importlib.invalidate_caches()
        try:
            return importlib.import_module(name)
        finally:
            sys.path.remove(str(root))
            sys.dont_write_bytecode = write_bytecode
            _projects[str(root)].update({
                new: _Loaded(module, _stamp(module))
                for new, module in list(sys.modules.items())
                if new not in before and _belongs_to(new, module, root)
            })


__all__ = ["import_project_module"]
