"""Tool calling support — @tool decorator, schema generation, and tool loading."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar, get_type_hints, overload

from pydantic import TypeAdapter

from binex.tools.project_modules import import_project_module

_F = TypeVar("_F", bound=Callable[..., Any])

logger = logging.getLogger(__name__)


@dataclass
class ToolDefinition:
    """Runtime representation of a tool available to an LLM agent."""

    name: str
    description: str
    parameters: dict[str, Any]
    callable: Callable[..., Any] | None = None
    is_async: bool = False
    # Run a sync tool on the event-loop thread instead of a worker thread (#166).
    inline: bool = False
    _mcp_server: str | None = None

    def to_openai_schema(self) -> dict[str, Any]:
        """Return an OpenAI-compatible tool schema dict."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# ---------------------------------------------------------------------------
# Type mapping for schema generation
# ---------------------------------------------------------------------------

_TYPE_MAP: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


# ---------------------------------------------------------------------------
# @tool decorator
# ---------------------------------------------------------------------------

@overload
def tool(fn: _F) -> _F: ...

@overload
def tool(
    fn: None = None,
    *,
    description: str | None = None,
    name: str | None = None,
    parameter_descriptions: dict[str, str] | None = None,
    inline: bool = False,
) -> Callable[[_F], _F]: ...

def tool(
    fn: Callable[..., Any] | None = None,
    *,
    description: str | None = None,
    name: str | None = None,
    parameter_descriptions: dict[str, str] | None = None,
    inline: bool = False,
) -> Any:
    """Decorator that marks a function as a Binex tool.

    Can be used bare (``@tool``) or with arguments
    (``@tool(description="...")``). A synchronous tool runs in a worker thread
    so it cannot freeze other nodes (#166); ``inline=True`` keeps it on the
    event-loop thread, for code that must not leave it.
    """

    def _wrap(func: _F) -> _F:
        func._binex_tool = {  # type: ignore[attr-defined]
            "name": name,
            "description": description,
            "parameter_descriptions": parameter_descriptions,
            "inline": inline,
        }
        return func

    if fn is not None:
        # Bare @tool without arguments
        return _wrap(fn)
    return _wrap


# ---------------------------------------------------------------------------
# Schema generation
# ---------------------------------------------------------------------------

def _type_schema(hint: Any) -> dict[str, Any]:
    """JSON Schema of a type hint; a string if it has none."""
    if hint in _TYPE_MAP:
        return {"type": _TYPE_MAP[hint]}
    try:
        schema = dict(TypeAdapter(hint).json_schema())
    except Exception:  # a class pydantic knows nothing about
        schema = {}
    if "anyOf" in schema:
        # `int | None`: not every provider accepts a null type, and leaving the
        # argument out says the same.
        options = [option for option in schema["anyOf"] if option != {"type": "null"}]
        schema["anyOf"] = options
        if len(options) == 1:
            del schema["anyOf"]
            schema.update(options[0])
    return schema or {"type": "string"}


def _build_param_property(
    param_name: str,
    param: inspect.Parameter,
    hints: dict[str, Any],
    param_descs: dict[str, str],
) -> tuple[dict[str, Any], bool]:
    """Build a single JSON Schema property for a function parameter.

    Returns ``(property_dict, is_required)``.
    """
    prop = _type_schema(hints.get(param_name, str))
    if param_name in param_descs:
        prop["description"] = param_descs[param_name]
    is_required = param.default is inspect.Parameter.empty
    return prop, is_required


def tool_definition_from_function(func: Callable[..., Any]) -> ToolDefinition:
    """ToolDefinition for a Python function (``@tool`` metadata honoured)."""
    fn_schema = build_tool_schema(func)["function"]
    meta: dict[str, Any] = getattr(func, "_binex_tool", {})
    return ToolDefinition(
        name=fn_schema["name"],
        description=fn_schema["description"],
        parameters=fn_schema["parameters"],
        callable=func,
        is_async=inspect.iscoroutinefunction(func),
        inline=bool(meta.get("inline", False)),
    )


def build_tool_schema(func: Callable[..., Any]) -> dict[str, Any]:
    """Generate an OpenAI-compatible function schema from a Python function.

    Uses type hints, docstring, and optional ``@tool`` metadata.
    """
    meta: dict[str, Any] = getattr(func, "_binex_tool", {})
    func_name = meta.get("name") or func.__name__
    func_desc = meta.get("description") or (func.__doc__ or "").strip().split("\n")[0] or func_name
    param_descs: dict[str, str] = meta.get("parameter_descriptions") or {}

    sig = inspect.signature(func)
    try:
        hints = get_type_hints(func)
    except Exception:
        logger.debug("Failed to resolve type hints for %s", func.__name__, exc_info=True)
        hints = {}

    properties: dict[str, Any] = {}
    required: list[str] = []
    definitions: dict[str, Any] = {}  # models that the properties refer to
    more_allowed = False  # **kwargs

    for param_name, param in sig.parameters.items():
        if param_name in ("self", "cls") or param.kind is param.VAR_POSITIONAL:
            continue
        if param.kind is param.VAR_KEYWORD:
            more_allowed = True
            continue
        prop, is_required = _build_param_property(param_name, param, hints, param_descs)
        definitions.update(prop.pop("$defs", {}))
        properties[param_name] = prop
        if is_required:
            required.append(param_name)

    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    if definitions:
        schema["$defs"] = definitions
    if more_allowed:
        schema["additionalProperties"] = True

    return {
        "type": "function",
        "function": {
            "name": func_name,
            "description": func_desc,
            "parameters": schema,
        },
    }


# ---------------------------------------------------------------------------
# Tool loading
# ---------------------------------------------------------------------------

def load_python_tool(uri: str, workflow_dir: str | None = None) -> ToolDefinition:
    """Load a tool from a ``python://module.function`` URI.

    With *workflow_dir*, modules in that folder are found as well, see
    :mod:`binex.tools.project_modules`.
    """
    if not uri.startswith("python://"):
        raise ValueError(f"Invalid tool URI: {uri!r} (must start with 'python://')")

    path_part = uri[len("python://"):]
    last_dot = path_part.rfind(".")
    if last_dot == -1:
        raise ValueError(f"Invalid tool URI: {uri!r} (must be python://module.function)")

    module_path = path_part[:last_dot]
    func_name = path_part[last_dot + 1:]

    try:
        if workflow_dir:
            module = import_project_module(module_path, workflow_dir)
        else:
            module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ImportError(
            f"Cannot import module '{module_path}' for tool '{uri}'"
        ) from exc

    func = getattr(module, func_name, None)
    if func is None:
        raise AttributeError(
            f"Module '{module_path}' has no function '{func_name}'"
        )
    if not callable(func):
        raise TypeError(
            f"'{func_name}' in '{module_path}' is not callable"
        )

    return tool_definition_from_function(func)


def _resolve_inline_tool(tool_dict: dict[str, Any]) -> ToolDefinition:
    """Resolve an inline tool definition dict to a ToolDefinition."""
    name = tool_dict.get("name", "unnamed_tool")
    description = tool_dict.get("description", name)
    raw_params = tool_dict.get("parameters", {})

    # Convert simplified YAML params to JSON Schema
    properties: dict[str, Any] = {}
    required: list[str] = []
    for pname, pspec in raw_params.items():
        if isinstance(pspec, dict):
            properties[pname] = pspec
        else:
            properties[pname] = {"type": "string"}
        required.append(pname)

    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required

    return ToolDefinition(
        name=name,
        description=description,
        parameters=schema,
        callable=None,
        is_async=False,
    )


def resolve_tools(
    tools_spec: list[str | dict[str, Any]],
    workflow_dir: str | None = None,
    mcp_manager: Any | None = None,
) -> list[ToolDefinition]:
    """Resolve a list of tool specs (URIs or inline dicts) to ToolDefinitions.

    For ``mcp://`` URIs, an *mcp_manager* (McpClientManager) must be provided.
    MCP tools are returned as placeholders with ``_mcp_server`` attribute set;
    the LLM adapter resolves them asynchronously at execution time.
    """
    result: list[ToolDefinition] = []
    for spec in tools_spec:
        if isinstance(spec, str):
            if spec.startswith("python://"):
                result.append(load_python_tool(spec, workflow_dir=workflow_dir))
            elif spec.startswith("builtin://"):
                from binex.tools.builtins import get_builtin
                name = spec[len("builtin://"):]
                result.append(get_builtin(name))
            elif spec.startswith("mcp://"):
                if mcp_manager is None:
                    raise ValueError(
                        f"Tool '{spec}' requires mcp_servers config "
                        f"in workflow YAML"
                    )
                server_name = spec[len("mcp://"):]
                result.append(ToolDefinition(
                    name=f"__mcp_pending_{server_name}",
                    description=f"MCP tools from server '{server_name}'",
                    parameters={"type": "object", "properties": {}},
                    callable=None,
                    is_async=True,
                    _mcp_server=server_name,
                ))
            else:
                raise ValueError(f"Unsupported tool URI scheme: {spec!r}")
        elif isinstance(spec, dict):
            result.append(_resolve_inline_tool(spec))
        else:
            raise TypeError(f"Invalid tool spec type: {type(spec)}")
    return result


@dataclass(frozen=True)
class ToolCallOutcome:
    """What a tool call returned (``result``, the text sent back to the model),
    and ``error`` set when the tool failed rather than answered (#155)."""

    result: str
    error: str | None = None


async def run_tool_call(
    tool_def: ToolDefinition,
    arguments: dict[str, Any],
) -> ToolCallOutcome:
    """Execute a tool call; failures are reported in ``error``, never raised."""
    if tool_def.callable is None:
        message = (
            f"Error: Tool '{tool_def.name}' has no handler function. "
            f"Define it via python:// URI."
        )
        return ToolCallOutcome(message, error="no handler")
    try:
        if tool_def.is_async:
            result = await tool_def.callable(**arguments)
        elif tool_def.inline:
            result = tool_def.callable(**arguments)
        else:
            # Off the event loop (#166): a sync tool (shell_command, file I/O,
            # a user's python:// function) must not freeze every other node.
            # A cancelled run cannot interrupt the thread; it finishes on its own.
            result = await asyncio.to_thread(tool_def.callable, **arguments)
        return ToolCallOutcome(str(result))
    except Exception as exc:
        return ToolCallOutcome(
            f"Error executing tool '{tool_def.name}': {exc}",
            error=f"{type(exc).__name__}: {exc}",
        )


async def execute_tool_call(
    tool_def: ToolDefinition,
    arguments: dict[str, Any],
) -> str:
    """Execute a tool call and return the result as a string."""
    return (await run_tool_call(tool_def, arguments)).result


__all__ = [
    "ToolDefinition",
    "build_tool_schema",
    "ToolCallOutcome",
    "tool_definition_from_function",
    "execute_tool_call",
    "run_tool_call",
    "load_python_tool",
    "resolve_tools",
    "tool",
]
