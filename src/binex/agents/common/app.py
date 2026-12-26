"""The HTTP contract shared by the reference agents."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, Header, HTTPException

from binex.agent_tokens import is_authorized, required_token
from binex.browser_guard import RefuseBrowsers
from binex.models.artifact import Artifact, Lineage


class ReferenceAgent(Protocol):
    async def execute(
        self, task_id: str, run_id: str, input_artifacts: list[Artifact],
    ) -> list[Artifact]:
        ...


def create_agent_app(name: str, get_agent: Callable[[], ReferenceAgent]) -> FastAPI:
    """App of the agent *name*; ``get_agent`` is called on every request.

    With ``BINEX_AGENT_TOKEN`` set, everything but ``/health`` requires it.
    """
    token = required_token()

    async def check_token(authorization: Annotated[str | None, Header()] = None) -> None:
        if token is not None and not is_authorized(authorization, token):
            raise HTTPException(
                401, "Invalid or missing token", headers={"WWW-Authenticate": "Bearer"},
            )

    app = FastAPI(title=f"Binex {name.capitalize()} Agent")
    app.add_middleware(RefuseBrowsers)

    @app.post("/execute", dependencies=[Depends(check_token)])
    async def execute(payload: dict[str, Any]) -> dict[str, Any]:
        task_id = payload.get("task_id", "unknown")
        run_id = payload.get("run_id", f"run_{uuid.uuid4().hex[:8]}")
        input_artifacts = [
            Artifact(
                id=a.get("id", f"art_{uuid.uuid4().hex[:8]}"),
                run_id=run_id,
                type=a.get("type", "input"),
                content=a.get("content"),
                lineage=Lineage(produced_by="external", derived_from=[]),
            )
            for a in payload.get("artifacts", [])
        ]

        results = await get_agent().execute(task_id, run_id, input_artifacts)
        return {
            "artifacts": [
                {"id": r.id, "type": r.type, "content": r.content}
                for r in results
            ]
        }

    @app.post("/cancel", dependencies=[Depends(check_token)])
    async def cancel(payload: dict[str, Any]) -> dict[str, Any]:
        return {"status": "acknowledged"}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy", "agent": name}

    return app
