"""Gateway API endpoints — start, stop, status of the project's A2A gateway."""

from __future__ import annotations

import asyncio
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from binex.gateway.config import DEFAULT_PORT, GatewayConfig, load_gateway_config

router = APIRouter(prefix="/gateway", tags=["gateway"])

# How long /start waits for the gateway to answer before it returns anyway.
START_TIMEOUT_SECONDS = 15.0


@dataclass(frozen=True)
class GatewayTarget:
    """Where a gateway listens, and what it wants to see in a request."""

    url: str = f"http://127.0.0.1:{DEFAULT_PORT}"
    headers: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def of(
        cls, config: GatewayConfig, host: str | None = None, port: int | None = None,
    ) -> GatewayTarget:
        host = host or config.host
        if host in ("0.0.0.0", "::"):  # listens everywhere; ask on this computer
            host = "127.0.0.1"
        if ":" in host:
            host = f"[{host}]"
        headers = {"X-API-Key": config.auth.keys[0].key} if config.auth else {}
        return cls(f"http://{host}:{port or config.port}", headers)


# The gateway started from here: its process and its address
_gateway_process: subprocess.Popen[bytes] | None = None
_gateway_target: GatewayTarget | None = None


class GatewayConfigError(Exception):
    """gateway.yaml cannot be used; the message never repeats its values."""


class GatewayStartRequest(BaseModel):
    config: str | None = None
    host: str | None = None
    port: int | None = None


def _load_config(path: str | None = None) -> GatewayConfig | None:
    try:
        return load_gateway_config(path)
    except ValidationError as exc:
        # str(exc) would show the values, and API keys are among them.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'config'}: {e['msg']}" for e in exc.errors()
        )
        raise GatewayConfigError(f"Invalid gateway config: {problems}") from None
    except ValueError as exc:  # an environment variable that is not set
        raise GatewayConfigError(str(exc)) from None
    except Exception as exc:  # unreadable, or not YAML
        raise GatewayConfigError(f"Cannot read the gateway config: {type(exc).__name__}") from None


def _is_running() -> bool:
    return _gateway_process is not None and _gateway_process.poll() is None


def current_target() -> GatewayTarget:
    """The gateway started from here, else the one that gateway.yaml describes."""
    if _is_running() and _gateway_target is not None:
        return _gateway_target
    config = _load_config()
    return GatewayTarget.of(config) if config is not None else GatewayTarget()


async def fetch_agents(target: GatewayTarget) -> list[dict[str, Any]]:
    """The agents of a running gateway. Raises ``httpx.HTTPError`` or ``ValueError``."""
    async with httpx.AsyncClient(timeout=3.0) as client:
        response = await client.get(f"{target.url}/agents", headers=target.headers)
        response.raise_for_status()
        data = response.json()
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, list):
        raise ValueError("not the reply of a gateway")
    return agents


async def _is_taken(target: GatewayTarget) -> bool:
    url = httpx.URL(target.url)
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(url.host, url.port), 2)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


def _refused(message: str) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": message})


@router.post("/start")
async def gateway_start(req: GatewayStartRequest) -> JSONResponse:
    """Start the A2A gateway as a subprocess and wait until it answers."""
    global _gateway_process, _gateway_target

    if _gateway_process is not None and _is_running():
        return JSONResponse({
            "status": "already_running",
            "pid": _gateway_process.pid,
        })

    try:
        config = _load_config(req.config)
    except GatewayConfigError as exc:
        return _refused(str(exc))
    if config is None:
        return _refused("No gateway config found: create gateway.yaml in the project directory")

    cmd = [sys.executable, "-m", "binex", "gateway"]
    if req.config:
        cmd.extend(["--config", req.config])
    if req.host:
        cmd.extend(["--host", req.host])
    if req.port is not None:
        cmd.extend(["--port", str(req.port)])

    target = GatewayTarget.of(config, req.host, req.port)
    if await _is_taken(target):
        return JSONResponse(status_code=409, content={
            "error": f"Something already listens on {target.url}, perhaps another gateway",
        })
    # A file, not a pipe: nobody reads a pipe while the gateway runs, and a full one blocks it.
    with tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=stderr)
        _gateway_process, _gateway_target = process, target
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while process.poll() is None and time.monotonic() < deadline:
            try:
                await fetch_agents(target)
                break
            except (httpx.HTTPError, ValueError):
                await asyncio.sleep(0.1)
        if process.poll() is not None:
            stderr.seek(0)
            lines = stderr.read().decode(errors="replace").strip().splitlines()
            errors = [line for line in lines if "error" in line.lower()] or lines[-1:]
            reason = errors[-1].strip() if errors else f"exit code {process.returncode}"
            return JSONResponse(
                status_code=502, content={"error": f"The gateway stopped: {reason}"},
            )

    return JSONResponse({
        "status": "started",
        "pid": process.pid,
    })


@router.post("/stop")
async def gateway_stop() -> JSONResponse:
    """Stop the gateway subprocess."""
    global _gateway_process

    if _gateway_process is None or _gateway_process.poll() is not None:
        _gateway_process = None
        return JSONResponse({"status": "not_running"})

    pid = _gateway_process.pid
    _gateway_process.send_signal(signal.SIGINT)

    try:
        await asyncio.to_thread(_gateway_process.wait, timeout=30)
    except subprocess.TimeoutExpired:
        _gateway_process.kill()
        await asyncio.to_thread(_gateway_process.wait, timeout=5)

    _gateway_process = None
    return JSONResponse({"status": "stopped", "pid": pid})


@router.get("/process-status")
async def gateway_process_status() -> JSONResponse:
    """Check if the gateway subprocess is running."""
    running = _is_running()
    pid = _gateway_process.pid if running and _gateway_process else None

    return JSONResponse({
        "running": running,
        "pid": pid,
    })
