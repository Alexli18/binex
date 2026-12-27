"""What ``shell_command`` may run, read and pass on.

Executables outside the allowlist are blocked unless the operator explicitly widens
the policy, so a prompt-injected or confused agent cannot run rm/curl/python/etc.
See issue #58.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

from binex.tools.project_files import (
    SECRET_FILE_GLOBS,
    STORE_DIR,
    FileAccessError,
    check_readable,
    store_root,
)

DEFAULT_ALLOWLIST = frozenset({
    "ls", "cat", "head", "tail", "grep", "wc", "echo", "pwd", "find", "sort",
    "uniq", "cut", "tr", "date", "basename", "dirname", "stat", "file", "which",
})

# These take no file names
_OPENS_NO_FILES = frozenset({"echo", "pwd", "tr", "basename", "dirname", "which"})

# Everything else in the environment may be a key
_ENVIRONMENT = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TZ", "TMPDIR", "TMP", "TEMP",
    "LANG", "LANGUAGE", "SYSTEMROOT", "PATHEXT", "COMSPEC", "USERPROFILE",
})


def _names_from(variable: str) -> set[str]:
    return {x.strip() for x in os.environ.get(variable, "").split(",") if x.strip()}


def environment() -> dict[str, str]:
    """The environment of the started program: without the API keys of this process."""
    wanted = _ENVIRONMENT | _names_from("BINEX_SHELL_ENV")
    return {k: v for k, v in os.environ.items() if k in wanted or k.startswith("LC_")}


def _is_cluster(arg: str, letters: str) -> bool:
    """Is *arg* short options (``-rn``) with one of *letters*, maybe as a value?"""
    return arg[:1] == "-" and arg[1:2] != "-" and any(c in arg for c in letters)


def _unsafe_argument(name: str, args: list[str]) -> str | None:
    """An argument with which an allowlisted reader does more than read its operands."""
    if name == "find":
        actions = ("-exec", "-ok", "-delete", "-fprint", "-fls")
        return next((a for a in args if a.startswith(actions)), None)
    if name == "sort":  # long options may be shortened, short ones joined: -ro FILE
        # --files0-from: the names of the files to read are in a file
        return next((
            a for a in args
            if a.startswith(("--o", "--co", "--fil")) or _is_cluster(a, "o")
        ), None)
    if name == "uniq":
        return _uniq_output(args)
    if name == "file":
        return next((a for a in args if a.startswith("--c") or _is_cluster(a, "C")), None)
    return None


def _uniq_output(args: list[str]) -> str | None:
    """The second operand of ``uniq INPUT OUTPUT``, or whatever may be one.

    Only known forms of options count as options. After the first operand macOS
    takes everything as an operand, also ``-c``.
    """
    rest = list(args)
    while rest and rest[0] != "--":
        if rest[0] in ("-f", "-s", "-w") and rest[1:2] and rest[1].isdigit():
            del rest[:2]
        elif re.fullmatch(r"-[cdDiuz]+|-[fsw]\d+|--[a-z][a-z-]*(=[\w-]+)?", rest[0]):
            del rest[0]
        else:
            break
    if rest[:1] == ["--"]:
        del rest[0]
    return rest[1] if len(rest) > 1 else None


def _is_system_program(executable: str, name: str) -> bool:
    found = shutil.which(name)
    return found is not None and os.path.realpath(found) == os.path.realpath(executable)


def _possible_paths(arg: str) -> Iterator[str]:
    """Whatever part of *arg* the program may take as a file name: ``-f.env``."""
    yield arg
    if arg.startswith("--"):
        yield arg.partition("=")[2]
    elif arg.startswith("-"):
        yield from (arg[i:] for i in range(2, len(arg)))


def _forbidden_file(args: list[str], *, folders: bool) -> str | None:
    """Why the program may not read an existing file that *args* name."""
    for arg in args:
        for part in _possible_paths(arg):
            if not part or part == "/dev/null" or not os.path.lexists(part):
                continue
            if not folders and os.path.isdir(part):
                continue
            try:
                check_readable(Path(part).resolve())
            except (FileAccessError, OSError, RuntimeError) as exc:
                return f"'{part}': {exc}"
    return None


def _may_recurse(args: list[str]) -> bool:
    """May this grep walk through folders? In doubt yes."""
    return any(a.startswith(("--r", "--d")) or _is_cluster(a, "rRd") for a in args)


def _permits(name: str) -> str:
    return f"BINEX_SHELL_ALLOW='{name}' permits it."


def checked_command(args: list[str]) -> tuple[list[str], str]:
    """The command to run and "", or the reason why it is refused."""
    if os.environ.get("BINEX_SHELL_ALLOW_ALL") == "1":
        return args, ""
    executable, rest = args[0], args[1:]
    name = os.path.basename(executable)
    extra = _names_from("BINEX_SHELL_ALLOW")
    if name in extra:  # allowed by name: with all of its options and files
        return args, ""
    if name not in DEFAULT_ALLOWLIST:
        allowed = ", ".join(sorted(DEFAULT_ALLOWLIST | extra))
        return [], (
            f"Error: command '{name}' is not permitted by the shell allowlist. "
            f"Allowed: {allowed}. Add it via BINEX_SHELL_ALLOW='{name},...' or set "
            f"BINEX_SHELL_ALLOW_ALL=1 to disable the allowlist (not recommended)."
        )
    # A file of the project can have the name of a system program
    if os.sep in executable and not _is_system_program(executable, name):
        return [], f"Error: '{executable}' is not the '{name}' of this system."
    if unsafe := _unsafe_argument(name, rest):
        return [], (
            f"Error: '{name}' with '{unsafe}' is not permitted: it can run programs, write "
            f"files or read files that are not named here. {_permits(name)}"
        )
    if name in _OPENS_NO_FILES:
        return args, ""
    recursive_grep = name == "grep" and _may_recurse(rest)
    reads_folders = recursive_grep or name not in ("grep", "cut", "sort")
    if reason := _forbidden_file(rest, folders=reads_folders):
        return [], f"Error: '{name}' is not permitted to read {reason}. {_permits(name)}"
    if not recursive_grep:
        return args, ""
    # Of --include and --exclude the last one counts. Behind an option without its
    # value, or behind "--", ours would not be options.
    if "--" in rest or rest[-1].startswith("-"):
        return [], (
            "Error: a recursive grep is permitted only with its options before the pattern "
            f"and the folder, and without '--'. {_permits(name)}"
        )
    excluded = [f"--exclude={glob}" for glob in SECRET_FILE_GLOBS]
    stores = {STORE_DIR, store_root().name}
    return [*args, *excluded, *(f"--exclude-dir={name}" for name in sorted(stores))], ""
