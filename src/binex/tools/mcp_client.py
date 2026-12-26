"""MCP client manager — connects to MCP servers, exposes tools as ToolDefinitions."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import anyio

from binex.models.workflow import McpServerConfig
from binex.tools._core import ToolDefinition

# Lazy imports — resolved at connect() time, but patchable at module level
ClientSession: Any = None
stdio_client: Any = None
sse_client: Any = None
StdioServerParameters: Any = None

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 30  # seconds — max wait for session.initialize()
CONNECTION_CLOSED = -32000  # the SDK's error code when the server is gone
CLOSE_TIMEOUT = 10  # seconds — the SDK itself gives a stdio server 2 s, then kills it


class McpToolError(Exception):
    """The tool ran and reported an error."""


@dataclass
class _Server:
    """One server and the task that owns its connection."""

    ready: asyncio.Future[Any]  # the session, or why there is none
    stop: asyncio.Event
    task: asyncio.Task[None]


async def _list_all_tools(session: Any) -> list[Any]:
    result = await session.list_tools()
    tools = list(result.tools)
    seen: set[str] = set()
    while True:
        cursor = getattr(result, "nextCursor", None)
        if not isinstance(cursor, str) or cursor in seen:
            return tools
        seen.add(cursor)
        result = await session.list_tools(cursor=cursor)
        tools.extend(result.tools)


class McpClientManager:
    """Manages connections to MCP servers declared in workflow YAML."""

    def __init__(self, servers: dict[str, McpServerConfig]) -> None:
        self._configs = dict(servers)
        self._clients: dict[str, Any] = {}
        self._servers: dict[str, _Server] = {}
        self._tools_cache: dict[str, list[ToolDefinition]] = {}
        self._gone: set[asyncio.Task[None]] = set()  # of servers that died

    @property
    def server_names(self) -> list[str]:
        """Return sorted list of configured server names."""
        return sorted(self._configs)

    @staticmethod
    def _ensure_mcp_imports() -> None:
        """Import MCP SDK lazily (only when actually connecting)."""
        global ClientSession, stdio_client, sse_client, StdioServerParameters  # noqa: N814
        if ClientSession is not None:
            return
        import mcp
        import mcp.client.sse
        import mcp.client.stdio

        ClientSession = mcp.ClientSession
        stdio_client = mcp.client.stdio.stdio_client
        StdioServerParameters = mcp.client.stdio.StdioServerParameters
        sse_client = mcp.client.sse.sse_client

    @staticmethod
    def _detect_transport(cfg: McpServerConfig) -> str:
        """Detect transport type from config."""
        return "stdio" if cfg.command else "sse"

    async def connect(self, name: str) -> None:
        """Connect to an MCP server by name."""
        if name not in self._configs:
            raise ValueError(f"Unknown MCP server: '{name}'")
        if name in self._clients:
            return  # already connected

        server = self._servers.get(name)
        if server is None:
            server = self._start(name)
        # Not awaited directly: cancelling one node must not cancel the future
        # that other nodes wait for.
        await asyncio.wait({server.ready})
        session = server.ready.result()
        # Unless close_all() ran in the meantime
        if self._servers.get(name) is server:
            self._clients[name] = {"session": session}

    def _start(self, name: str) -> _Server:
        """Start the task that opens, holds and closes the connection."""
        ready: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        stop = asyncio.Event()
        task = asyncio.create_task(
            self._hold_connection(name, ready, stop), name=f"mcp-{name}",
        )
        server = _Server(ready, stop, task)
        self._servers[name] = server
        return server

    async def _hold_connection(
        self, name: str, ready: asyncio.Future[Any], stop: asyncio.Event,
    ) -> None:
        """Open the connection, keep it until *stop*, close it.

        The SDK's contexts must be entered and exited by the same task (#186),
        while nodes connect from their own tasks and the run closes from its.
        """
        try:
            async with self._open_transport(name) as (read_stream, write_stream):
                try:
                    async with ClientSession(read_stream, write_stream) as session:
                        await asyncio.wait_for(session.initialize(), timeout=CONNECT_TIMEOUT)
                        logger.info("Connected to MCP server '%s'", name)
                        ready.set_result(session)
                        await stop.wait()
                except Exception as exc:
                    # Here, as the transport's task group would wrap it in a group.
                    if ready.done():
                        raise
                    ready.set_exception(exc)
            logger.info("Closed MCP server '%s'", name)
        except Exception as exc:
            if ready.done():
                logger.warning("Error closing MCP server '%s': %s", name, exc)
            else:
                ready.set_exception(exc)
        finally:
            if not ready.done():  # cancelled while connecting
                ready.set_exception(ConnectionError(f"MCP server '{name}' was closed"))
            ready.exception()  # retrieved: the waiting node may be gone
            if not stop.is_set():  # failed, or the connection broke: allow a new one
                self._servers.pop(name, None)
                self._clients.pop(name, None)

    def _open_transport(self, name: str) -> Any:
        cfg = self._configs[name]
        transport = self._detect_transport(cfg)
        logger.info("Connecting to MCP server '%s' via %s", name, transport)
        self._ensure_mcp_imports()
        if transport == "sse":
            return sse_client(cfg.url)
        return stdio_client(StdioServerParameters(
            command=cfg.command, args=cfg.args, env=cfg.env or None,
        ))

    async def get_tools(self, name: str) -> list[ToolDefinition]:
        """Get all tools from an MCP server as ToolDefinitions.

        Tool names are namespaced as ``{server_name}__{tool_name}``
        to prevent collisions with built-in tools or tools from other
        MCP servers.
        """
        if name not in self._configs:
            raise ValueError(f"Unknown MCP server: '{name}'")

        if name in self._tools_cache:
            return self._tools_cache[name]

        tools: list[ToolDefinition] = []
        for mcp_tool in await self._request(name, _list_all_tools):
            # CRIT-2 fix: namespace tool names to avoid collisions
            namespaced_name = f"{name}__{mcp_tool.name}"
            tool_def = ToolDefinition(
                name=namespaced_name,
                description=mcp_tool.description or mcp_tool.name,
                parameters=mcp_tool.inputSchema or {
                    "type": "object", "properties": {},
                },
                callable=self._make_tool_caller(name, mcp_tool.name),
                is_async=True,
            )
            tools.append(tool_def)

        self._tools_cache[name] = tools
        return tools

    def _make_tool_caller(
        self, server_name: str, tool_name: str,
    ) -> Any:
        """Create an async callable that invokes an MCP tool.

        Uses the original (non-namespaced) tool_name for the actual
        MCP call_tool invocation.
        """

        async def call_tool(**kwargs: Any) -> str:
            result = await self._request(
                server_name, lambda session: session.call_tool(tool_name, arguments=kwargs),
            )
            parts = []
            for content in result.content:
                if hasattr(content, "text"):
                    parts.append(content.text)
                else:
                    parts.append(str(content))
            text = "\n".join(parts)
            if getattr(result, "isError", False) is True:
                raise McpToolError(text)
            return text

        return call_tool

    async def _request(self, name: str, send: Callable[[Any], Awaitable[Any]]) -> Any:
        """Send a request to server *name*; one that died is started again.

        A request that the dead server never received is repeated. One during
        which it died is not: it may have had an effect, or have been the cause.
        """
        for last_try in (False, True):
            if name not in self._clients:
                await self.connect(name)
            client = self._clients[name]
            try:
                return await send(client["session"])
            except (anyio.ClosedResourceError, anyio.BrokenResourceError) as exc:
                self._forget(name, client)
                if last_try:
                    raise ConnectionError(f"MCP server '{name}' is not running") from exc
            except Exception as exc:
                error = getattr(exc, "error", None)
                if getattr(error, "code", None) != CONNECTION_CLOSED:
                    raise
                self._forget(name, client)
                raise ConnectionError(f"MCP server '{name}' stopped during the request") from exc
        raise AssertionError("unreachable")

    def _forget(self, name: str, client: dict[str, Any]) -> None:
        """Give up a dead connection, unless another node has replaced it already."""
        if self._clients.get(name) is not client:
            return
        logger.warning("MCP server '%s' stopped; it is started again when needed", name)
        del self._clients[name]
        server = self._servers.pop(name, None)
        if server is not None:
            server.stop.set()
            self._gone.add(server.task)

    async def close_all(self) -> None:
        """Close all MCP server connections and wait until they are closed."""
        servers, self._servers = self._servers, {}
        self._clients.clear()
        self._tools_cache.clear()
        for server in servers.values():
            server.stop.set()
            if not server.ready.done():  # still connecting: nothing to wait for
                server.task.cancel()
        gone, self._gone = self._gone, set()
        tasks = {server.task for server in servers.values()} | gone
        if not tasks:
            return
        _, late = await asyncio.wait(tasks, timeout=CLOSE_TIMEOUT)
        for task in late:
            logger.warning("%s did not close in %ds, cancelling", task.get_name(), CLOSE_TIMEOUT)
            task.cancel()
        if late:
            await asyncio.wait(late, timeout=CLOSE_TIMEOUT)
