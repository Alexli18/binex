"""Which files of the project the built-in tools may read and write.

The path comes from a model, and the model may follow a text it has read. So it
writes only into one folder, from which Binex starts nothing, and it does not read
the files that hold API keys.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePath

DEFAULT_OUTPUT_DIR = "output"

# As patterns too, for a program that walks through folders itself
SECRET_FILE_GLOBS = (".[eE][nN][vV]*", "[gG]ateway.y*ml")
STORE_DIR = ".binex"
_GATEWAY_CONFIGS = frozenset({"gateway.yaml", "gateway.yml"})
_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})


class FileAccessError(ValueError):
    """The tools may not touch this path."""


def _plain(part: str) -> str:
    """Some file systems ignore case, and HFS+ also invisible characters."""
    return "".join(c for c in part if c.isprintable()).casefold()


def names_git_data(path: PurePath) -> bool:
    """Is *path* in a ``.git``? Its config and hooks name commands that git runs."""
    return any(_plain(part) == ".git" for part in path.parts)


def names_secrets(path: PurePath) -> bool:
    """Is *path* a file with API keys: ``.env*``, the gateway config, the store?"""
    return any(
        name == STORE_DIR or name in _GATEWAY_CONFIGS
        or (name.startswith(".env") and name not in _ENV_TEMPLATES)
        for name in map(_plain, path.parts)
    )


def output_root() -> Path:
    """The folder ``write_file`` writes into (``BINEX_OUTPUT_DIR``)."""
    return Path(os.environ.get("BINEX_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR).resolve()


def store_root() -> Path:
    """The store holds snapshots of workflows, with the keys written in them."""
    return Path(os.environ.get("BINEX_STORE_PATH") or STORE_DIR).resolve()


def in_output_folder(path: Path) -> bool:
    """Is *path* in a separate output folder, whose files nothing may start?

    ``BINEX_OUTPUT_DIR=.`` makes the whole project the output, by the user's choice.
    """
    root = output_root()
    return not Path.cwd().resolve().is_relative_to(root) and path.resolve().is_relative_to(root)


def _relative(path: str) -> Path:
    if ".." in path:
        raise FileAccessError("path traversal ('..') not allowed")
    if Path(path).is_absolute():
        raise FileAccessError("absolute paths not allowed, use relative paths only")
    return Path(path)


def _refuse_keys(target: Path, root: Path) -> None:
    store = store_root()
    in_store = target.is_relative_to(store) and not root.is_relative_to(store)
    if in_store or names_secrets(target.relative_to(root)):
        raise FileAccessError("files with settings and keys of Binex are off limits")


def path_to_write(path: str) -> Path:
    """Where ``write_file`` puts *path*: ``a.md`` and ``output/a.md`` are the same file."""
    relative, root = _relative(path), output_root()
    target = relative.resolve()
    if not target.is_relative_to(root):
        target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise FileAccessError("path resolves outside the output folder")
    if target == root:
        raise FileAccessError("path names the output folder, not a file")
    if names_git_data(target.relative_to(root)):
        raise FileAccessError("the data of git is off limits, it can make git run commands")
    _refuse_keys(target, root)
    return target


def path_to_read(path: str) -> Path:
    """The file of the project named *path*, else the one in the output folder."""
    relative = _relative(path)
    candidates = (relative.resolve(), (output_root() / relative).resolve())
    target = next((c for c in candidates if c.exists()), candidates[0])
    check_readable(target)
    return target


def check_readable(target: Path) -> None:
    """Raise unless the resolved *target* is a file of the project without keys."""
    roots = [r for r in (Path.cwd().resolve(), output_root()) if target.is_relative_to(r)]
    if not roots:
        raise FileAccessError("path resolves outside working directory")
    for root in roots:
        _refuse_keys(target, root)


def shown(path: Path) -> str:
    """*path* as the tools accept it."""
    cwd = Path.cwd().resolve()
    root = output_root()
    return str(path.relative_to(cwd if path.is_relative_to(cwd) else root))
