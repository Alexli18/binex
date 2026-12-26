"""System API endpoints for Binex Web UI."""

from __future__ import annotations

import sys
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from binex.ui.api.gateway import GatewayConfigError, current_target, fetch_agents

router = APIRouter(prefix="/system", tags=["system"])


_BUILTIN_ADAPTERS = [
    {"name": "local", "type": "adapter", "builtin": True, "description": "Local Python agent"},
    {"name": "llm", "type": "adapter", "builtin": True, "description": "LLM via litellm"},
    {"name": "human", "type": "adapter", "builtin": True, "description": "Human approval"},
    {"name": "a2a", "type": "adapter", "builtin": True, "description": "A2A remote agent"},
]

_KNOWN_PLUGIN_DESCRIPTIONS: dict[str, str] = {
    "autogen": "AutoGen framework adapter",
    "crewai": "CrewAI framework adapter",
    "langchain": "LangChain framework adapter",
}


@router.get("/doctor")
async def doctor() -> JSONResponse:
    """Run basic health checks on the Binex environment."""
    checks = []

    # Python version
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 11)
    checks.append({
        "name": "Python Version",
        "status": "ok" if py_ok else "warn",
        "message": version if py_ok else f"{version} (3.11+ recommended)",
    })

    # SQLite store
    try:
        from binex.cli import get_stores
        exec_store, _ = get_stores()
        await exec_store.close()
        checks.append({
            "name": "SQLite Store",
            "status": "ok",
            "message": "Connected",
        })
    except Exception as exc:
        checks.append({
            "name": "SQLite Store",
            "status": "error",
            "message": str(exc),
        })

    # Artifact store
    try:
        from pathlib import Path
        artifacts_dir = Path(".binex/artifacts")
        if artifacts_dir.exists():
            checks.append({
                "name": "Artifact Store",
                "status": "ok",
                "message": ".binex/artifacts/ exists",
            })
        else:
            checks.append({
                "name": "Artifact Store",
                "status": "warn",
                "message": ".binex/artifacts/ not found (will be created on first run)",
            })
    except Exception as exc:
        checks.append({
            "name": "Artifact Store",
            "status": "error",
            "message": str(exc),
        })

    # LiteLLM
    try:
        from binex.llm_runtime import load_litellm
        await load_litellm()
        checks.append({
            "name": "LiteLLM",
            "status": "ok",
            "message": "Available",
        })
    except ImportError:
        checks.append({
            "name": "LiteLLM",
            "status": "error",
            "message": "Not installed (pip install litellm)",
        })

    return JSONResponse({"checks": checks})


@router.get("/plugins")
async def list_plugins() -> JSONResponse:
    """List built-in adapters and installed plugins."""
    plugins = list(_BUILTIN_ADAPTERS)

    # Discover installed plugins via entry points
    try:
        from binex.plugins import PluginRegistry
        registry = PluginRegistry()
        registry.discover()
        for p in registry.all_plugins():
            plugins.append({
                "name": p["prefix"],
                "type": "adapter",
                "builtin": False,
                "description": _KNOWN_PLUGIN_DESCRIPTIONS.get(
                    p["prefix"] or "", p.get("description") or p.get("name") or p["prefix"] or "",
                ),
                "version": p.get("version", None),
            })
    except Exception:
        pass  # Plugin discovery is best-effort

    return JSONResponse({"plugins": plugins})


@router.get("/gateway")
async def gateway_status() -> JSONResponse:
    """The gateway of this project: whether it answers, and its agents."""
    def reply(
        status: str, message: str, agents: list[dict[str, Any]] | None = None,
    ) -> JSONResponse:
        return JSONResponse({"status": status, "agents": agents or [], "message": message})

    try:
        target = current_target()
    except GatewayConfigError as exc:
        return reply("error", str(exc))
    try:
        agents = await fetch_agents(target)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code == 401:
            return reply("error", f"Gateway at {target.url} rejected the key from gateway.yaml")
        return reply("error", f"Gateway at {target.url} returned status {code}")
    except httpx.HTTPError:
        return reply("offline", f"No gateway at {target.url}")
    except ValueError:
        return reply("error", f"{target.url} answers, but it is not a gateway")
    return reply("online", f"Gateway running at {target.url}", [
        {
            "name": agent.get("name", "?"),
            "url": agent.get("endpoint", ""),
            "status": agent.get("health", "unknown"),
            "skills": agent.get("capabilities", []),
        }
        for agent in agents
    ])
