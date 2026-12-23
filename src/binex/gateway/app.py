"""A2A Gateway — FastAPI standalone server."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from binex.gateway import Gateway
from binex.gateway.config import AgentEntry, GatewayConfig
from binex.gateway.registry import AgentHealthStatus
from binex.gateway.router import RoutingRequest


class _AuthError(Exception):
    """Internal exception raised by auth dependency."""


def _error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": message})


def _describe(agent: AgentEntry, health: AgentHealthStatus | None) -> dict[str, Any]:
    return {
        "name": agent.name,
        "endpoint": agent.endpoint,
        "capabilities": agent.capabilities,
        "priority": agent.priority,
        "health": health.status if health else "unknown",
        "last_latency_ms": health.last_latency_ms if health else None,
    }


def _health_summary(gateway: Gateway) -> dict[str, Any]:
    """Number of agents per state, and the state of the gateway as a whole."""
    counts = {"alive": 0, "degraded": 0, "down": 0}
    if gateway.registry is not None:
        for agent in gateway.registry.all_agents():
            health = gateway.registry.get_health(agent.name)
            state = health.status if health else "alive"
            counts[state if state in counts else "down"] += 1
    total = sum(counts.values())

    overall = "healthy"
    if total and counts["down"] == total:
        overall = "unhealthy"
    elif counts["down"] or counts["degraded"]:
        overall = "degraded"
    return {
        "status": overall,
        "agents_total": total,
        **{f"agents_{state}": n for state, n in counts.items()},
    }


def create_app(config: GatewayConfig) -> FastAPI:
    """Build and return a FastAPI application wired to a Gateway instance."""

    gateway = Gateway(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await gateway.start()
        try:
            yield
        finally:
            await gateway.stop()

    app = FastAPI(title="Binex A2A Gateway", lifespan=lifespan)

    # ── Auth dependency ─────────────────────────────────────────────

    async def _require_auth(request: Request) -> None:
        """Dependency that enforces auth for protected endpoints."""
        if config.auth is None:
            return
        headers = {k.lower(): v for k, v in request.headers.items()}
        result = await gateway.auth.authenticate(headers)
        if not result.authenticated:
            raise _AuthError()

    # ── Exception handler for auth errors from dependencies ────────

    @app.exception_handler(_AuthError)
    async def auth_error_handler(request: Request, exc: _AuthError) -> JSONResponse:
        return _error(401, "Invalid or missing API key")

    # ── POST /route ─────────────────────────────────────────────────

    @app.post("/route")
    async def route(request: Request) -> JSONResponse:
        body = await request.json()
        routing_request = RoutingRequest(**body)

        # Forward headers to gateway.route() for auth
        headers = {k.lower(): v for k, v in request.headers.items()}

        try:
            result = await gateway.route(routing_request, headers=headers)
        except PermissionError as exc:
            return _error(401, str(exc))
        except ValueError as exc:
            return _error(404, str(exc))
        except RuntimeError as exc:
            return _error(502, str(exc))

        return JSONResponse(
            status_code=200,
            content=result.model_dump(),
        )

    # ── GET /health ─────────────────────────────────────────────────

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse(status_code=200, content=_health_summary(gateway))

    # ── GET /agents ─────────────────────────────────────────────────

    @app.get("/agents", dependencies=[Depends(_require_auth)])
    async def list_agents() -> JSONResponse:
        registry = gateway.registry
        agents = [
            _describe(agent, registry.get_health(agent.name)) for agent in registry.all_agents()
        ] if registry is not None else []
        return JSONResponse(status_code=200, content={"agents": agents})

    # ── GET /agents/{name} ──────────────────────────────────────────

    @app.get("/agents/{name}", dependencies=[Depends(_require_auth)])
    async def get_agent(name: str) -> JSONResponse:
        registry = gateway.registry
        agent = registry.get_agent(name) if registry is not None else None
        if registry is None or agent is None:
            return _error(404, f"Agent '{name}' not found")
        h = registry.get_health(name)
        return JSONResponse(status_code=200, content={
            **_describe(agent, h),
            "last_check": h.last_check.isoformat() if h and h.last_check else None,
            "consecutive_failures": h.consecutive_failures if h else 0,
        })

    # ── POST /agents/refresh ───────────────────────────────────────

    @app.post("/agents/refresh", dependencies=[Depends(_require_auth)])
    async def refresh_agents() -> JSONResponse:
        if gateway.health_checker is not None:
            results = await gateway.health_checker.check_all()
        else:
            results = {}
        return JSONResponse(
            status_code=200,
            content={
                "refreshed": len(results),
                "results": results,
            },
        )

    return app
