"""Built-in tools registry — 10 tools with safe defaults."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePath
from typing import Any

from binex.tools._core import ToolDefinition, tool, tool_definition_from_function

_BUILTIN_REGISTRY: dict[str, ToolDefinition] = {}


def register_builtin(tool_def: ToolDefinition) -> None:
    """Register a built-in tool."""
    _BUILTIN_REGISTRY[tool_def.name] = tool_def


def get_builtin(name: str) -> ToolDefinition:
    """Get a built-in tool by name. Raises ValueError if not found."""
    if name not in _BUILTIN_REGISTRY:
        raise ValueError(
            f"Unknown built-in tool: '{name}'. "
            f"Available: {', '.join(sorted(_BUILTIN_REGISTRY))}"
        )
    return _BUILTIN_REGISTRY[name]


def list_builtins() -> list[str]:
    """Return sorted list of available built-in tool names."""
    return sorted(_BUILTIN_REGISTRY)


def _register_tool(func: Callable[..., Any]) -> None:
    """Helper to register a @tool-decorated function."""
    register_builtin(tool_definition_from_function(func))


# ---------------------------------------------------------------------------
# 1. calculator — safe math evaluation
# ---------------------------------------------------------------------------

@tool(description="Evaluate a mathematical expression safely (supports math functions)")
def calculator(expression: str) -> str:
    """Evaluate a mathematical expression safely."""
    import math

    allowed = {
        k: v for k, v in math.__dict__.items()
        if not k.startswith("_")
    }
    allowed["abs"] = abs
    allowed["round"] = round
    allowed["min"] = min
    allowed["max"] = max
    allowed["math"] = math
    try:
        import ast
        tree = ast.parse(expression, mode="eval")
        # Allow only safe AST nodes (literals, operators, calls to allowed names)
        safe_nodes = (
            ast.Expression, ast.BinOp, ast.UnaryOp, ast.Call, ast.Constant,
            ast.Name, ast.Load, ast.Add, ast.Sub, ast.Mult, ast.Div,
            ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd,
            ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
            ast.BoolOp, ast.And, ast.Or, ast.IfExp, ast.Tuple, ast.List,
            ast.Attribute,
        )
        for node in ast.walk(tree):
            if not isinstance(node, safe_nodes):
                return f"Error: disallowed expression node: {type(node).__name__}"
            if isinstance(node, ast.Name) and node.id not in allowed:
                return f"Error: name '{node.id}' is not allowed"
            # Attributes of any other object lead to the whole interpreter.
            if isinstance(node, ast.Attribute) and not (
                isinstance(node.value, ast.Name) and node.value.id == "math"
                and not node.attr.startswith("_")
            ):
                return f"Error: attribute '{node.attr}' is not allowed"
        code = compile(tree, "<calculator>", "eval")
        result = eval(code, {"__builtins__": {}}, allowed)  # noqa: S307
        return str(result)
    except Exception as exc:
        return f"Error: {exc}"


# ---------------------------------------------------------------------------
# 2. dice_roll — D&D dice notation (NdM+K)
# ---------------------------------------------------------------------------

@tool(description="Roll dice using D&D notation (e.g. 2d6+3, 1d20, 4d6)")
def dice_roll(notation: str) -> str:
    """Roll dice using NdM+K notation."""
    import random
    import re

    match = re.fullmatch(r"(\d+)d(\d+)([+-]\d+)?", notation.strip().lower())
    if not match:
        return f"Error: invalid dice notation '{notation}'. Use format NdM or NdM+K (e.g. 2d6+3)"

    count = int(match.group(1))
    sides = int(match.group(2))
    modifier = int(match.group(3)) if match.group(3) else 0

    if count < 1 or count > 100:
        return "Error: dice count must be 1-100"
    if sides < 2 or sides > 1000:
        return "Error: dice sides must be 2-1000"

    rolls = [random.randint(1, sides) for _ in range(count)]
    total = sum(rolls) + modifier

    mod_str = f"{modifier:+d}" if modifier else ""
    return f"{notation}: [{', '.join(str(r) for r in rolls)}]{mod_str} = {total}"


# ---------------------------------------------------------------------------
# 3. fetch_url — async HTTP GET
# ---------------------------------------------------------------------------

@tool(description="Fetch contents of a URL via HTTP GET")
async def fetch_url(url: str) -> str:
    """Fetch URL contents (public addresses only — see SSRF policy)."""
    from binex.tools.ssrf import BlockedURLError, guarded_fetch

    try:
        resp = await guarded_fetch("GET", url)
        resp.raise_for_status()
        text = str(resp.text)
        if len(text) > 50_000:
            text = text[:50_000] + "\n...(truncated to 50KB)"
        return text
    except BlockedURLError as exc:
        return f"Error: blocked URL — {exc}"
    except Exception as exc:
        return f"Error fetching {url}: {exc}"


# ---------------------------------------------------------------------------
# 4. http_request — async HTTP with method
# ---------------------------------------------------------------------------

@tool(description="Make an HTTP request (GET/POST/PUT/DELETE)")
async def http_request(url: str, method: str = "GET", body: str = "") -> str:
    """Make an HTTP request (public addresses only — see SSRF policy)."""
    from binex.tools.ssrf import BlockedURLError, guarded_fetch

    method = method.upper()
    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH"):
        return f"Error: unsupported method '{method}'"

    send_body = body if body and method in ("POST", "PUT", "PATCH") else None
    headers = {"Content-Type": "application/json"} if send_body else None
    try:
        resp = await guarded_fetch(method, url, content=send_body, headers=headers)
        text = str(resp.text)
        if len(text) > 50_000:
            text = text[:50_000] + "\n...(truncated to 50KB)"
        return f"HTTP {resp.status_code}\n{text}"
    except BlockedURLError as exc:
        return f"Error: blocked URL — {exc}"
    except Exception as exc:
        return f"Error: {exc}"


# ---------------------------------------------------------------------------
# 5. web_search — async web search via DuckDuckGo HTML
# ---------------------------------------------------------------------------

@tool(description="Search the web and return results")
async def web_search(query: str) -> str:
    """Search the web using DuckDuckGo."""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
                headers={"User-Agent": "Binex/1.0"},
            )
            resp.raise_for_status()
            text = resp.text
            if len(text) > 50_000:
                text = text[:50_000]
            return text
    except Exception as exc:
        return f"Error searching: {exc}"


# ---------------------------------------------------------------------------
# 6. read_file — sandbox: relative paths only
# ---------------------------------------------------------------------------

@tool(description="Read file contents (workflow directory only, relative paths)")
def read_file(path: str) -> str:
    """Read a file. Only relative paths within the working directory are allowed."""
    from pathlib import Path

    if ".." in path:
        return "Error: path traversal ('..') not allowed"

    p = Path(path)
    if p.is_absolute():
        return "Error: absolute paths not allowed, use relative paths only"

    try:
        resolved = p.resolve()
        cwd = Path.cwd().resolve()
        if not resolved.is_relative_to(cwd):
            return "Error: path resolves outside working directory"
        return resolved.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"Error: file not found: {path}"
    except Exception as exc:
        return f"Error reading {path}: {exc}"


# ---------------------------------------------------------------------------
# 7. write_file — sandbox: relative paths only, max 10MB
# ---------------------------------------------------------------------------

def names_git_data(path: PurePath) -> bool:
    """Is *path* in a ``.git``? Its config and hooks name commands that git runs.

    Some file systems ignore case, and HFS+ also invisible characters.
    """
    return any(
        "".join(c for c in part if c.isprintable()).casefold() == ".git" for part in path.parts
    )


@tool(description="Write content to a file (workflow directory only, max 10MB)")
def write_file(path: str, content: str) -> str:
    """Write to a file. Only relative paths, max 10MB."""
    from pathlib import Path

    if ".." in path:
        return "Error: path traversal ('..') not allowed"

    p = Path(path)
    if p.is_absolute():
        return "Error: absolute paths not allowed, use relative paths only"

    max_size = 10 * 1024 * 1024
    if len(content) > max_size:
        return f"Error: content exceeds max file size (10MB), got {len(content)} bytes"

    try:
        resolved = p.resolve()
        cwd = Path.cwd().resolve()
        if not resolved.is_relative_to(cwd):
            return "Error: path resolves outside working directory"
        if names_git_data(resolved.relative_to(cwd)):
            return "Error: the data of git is off limits, it can make git run commands"
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        return f"Written {len(content)} bytes to {path}"
    except Exception as exc:
        return f"Error writing {path}: {exc}"


# ---------------------------------------------------------------------------
# 8. shell_command — subprocess with timeout, output limit, and an allowlist
# ---------------------------------------------------------------------------

# Executables permitted by default. Everything else is blocked unless the
# operator explicitly widens the policy — so a prompt-injected or confused agent
# cannot run rm/curl/python/etc. See issue #58.
_SHELL_DEFAULT_ALLOWLIST = frozenset({
    "ls", "cat", "head", "tail", "grep", "wc", "echo", "pwd", "find", "sort",
    "uniq", "cut", "tr", "date", "basename", "dirname", "stat", "file", "which",
})


def _unsafe_argument(executable: str, args: list[str]) -> str | None:
    """An argument with which an allowlisted reader starts programs or writes files."""
    import os

    name = os.path.basename(executable)
    if name == "find":
        actions = ("-exec", "-ok", "-delete", "-fprint", "-fls")
        return next((a for a in args if a.startswith(actions)), None)
    if name == "sort":  # long options may be shortened, short ones joined: -ro FILE
        return next((
            a for a in args
            if a.startswith(("--o", "--co")) or (a[:1] == "-" and a[1:2] != "-" and "o" in a)
        ), None)
    if name == "uniq":
        return _uniq_output(args)
    if name == "file":
        return next((
            a for a in args
            if a.startswith("--c") or (a[:1] == "-" and a[1:2] != "-" and "C" in a)
        ), None)
    return None


def _is_system_program(executable: str, name: str) -> bool:
    import os
    import shutil

    found = shutil.which(name)
    return found is not None and os.path.realpath(found) == os.path.realpath(executable)


def _uniq_output(args: list[str]) -> str | None:
    """The second operand of ``uniq INPUT OUTPUT``, or whatever may be one.

    Only known forms of options count as options. After the first operand macOS
    takes everything as an operand, also ``-c``.
    """
    import re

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


def _shell_allowed(executable: str, args: list[str]) -> tuple[bool, str]:
    """Decide whether ``executable`` may run under the current shell policy."""
    import os

    if os.environ.get("BINEX_SHELL_ALLOW_ALL") == "1":
        return True, ""
    name = os.path.basename(executable)
    extra = {
        x.strip() for x in os.environ.get("BINEX_SHELL_ALLOW", "").split(",")
        if x.strip()
    }
    if name in extra:  # allowed by name: with all of its options
        return True, ""
    if name in _SHELL_DEFAULT_ALLOWLIST:
        # A file of the project can have the name of a system program
        if os.sep in executable and not _is_system_program(executable, name):
            return False, f"Error: '{executable}' is not the '{name}' of this system."
        unsafe = _unsafe_argument(executable, args)
        if unsafe is None:
            return True, ""
        return False, (
            f"Error: '{name}' with '{unsafe}' is not permitted: it can run programs or "
            f"write files. BINEX_SHELL_ALLOW='{name}' permits it."
        )
    allowed = ", ".join(sorted(_SHELL_DEFAULT_ALLOWLIST | extra))
    return False, (
        f"Error: command '{name}' is not permitted by the shell allowlist. "
        f"Allowed: {allowed}. Add it via BINEX_SHELL_ALLOW='{name},...' or set "
        f"BINEX_SHELL_ALLOW_ALL=1 to disable the allowlist (not recommended)."
    )


@tool(description="Execute an allowlisted shell command (timeout 30s, max output 10KB)")
def shell_command(command: str) -> str:
    """Execute a shell command, restricted to an allowlist of executables."""
    import shlex
    import subprocess

    try:
        args = shlex.split(command)
    except ValueError as exc:
        return f"Error: failed to parse command: {exc}"

    if not args:
        return "Error: empty command"

    ok, denial = _shell_allowed(args[0], args[1:])
    if not ok:
        return denial

    try:
        result = subprocess.run(
            args,
            shell=False,
            stdin=subprocess.DEVNULL,  # not the server's: `cat` would take MCP messages
            capture_output=True,
            text=True,
            timeout=30,
            cwd=".",
        )
        output = result.stdout
        if result.stderr:
            output += f"\nSTDERR:\n{result.stderr}"

        max_output = 10 * 1024
        if len(output) > max_output:
            output = output[:max_output] + "\n...(truncated to 10KB)"

        if result.returncode != 0:
            return f"Exit code: {result.returncode}\n{output}"
        return output if output else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: command timed out after 30 seconds"
    except Exception as exc:
        return f"Error: {exc}"


# ---------------------------------------------------------------------------
# 9. json_parse — parse JSON and extract fields
# ---------------------------------------------------------------------------

@tool(description="Parse JSON string and extract specified fields (comma-separated)")
def json_parse(json_string: str, fields: str = "") -> str:
    """Parse JSON and optionally extract fields."""
    import json

    try:
        data = json.loads(json_string)
    except json.JSONDecodeError as exc:
        return f"Error: invalid JSON — {exc}"

    if not fields.strip():
        return json.dumps(data, indent=2, ensure_ascii=False)

    result = {}
    for field in fields.split(","):
        field = field.strip()
        if not field:
            continue
        if isinstance(data, dict) and field in data:
            result[field] = data[field]
        else:
            result[field] = None

    if not result:
        return "No matching fields found"
    return json.dumps(result, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 10. random_choice — pick from comma-separated list
# ---------------------------------------------------------------------------

@tool(description="Pick a random item from a comma-separated list")
def random_choice(options: str) -> str:
    """Pick a random item from a comma-separated list."""
    import random

    items = [item.strip() for item in options.split(",") if item.strip()]
    if not items:
        return "Error: no options provided"
    return random.choice(items)


# ---------------------------------------------------------------------------
# Auto-register all tools
# ---------------------------------------------------------------------------

_register_tool(calculator)
_register_tool(dice_roll)
_register_tool(fetch_url)
_register_tool(http_request)
_register_tool(web_search)
_register_tool(read_file)
_register_tool(write_file)
_register_tool(shell_command)
_register_tool(json_parse)
_register_tool(random_choice)
