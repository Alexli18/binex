"""Token check of the reference agents."""

from __future__ import annotations

from typing import Annotated

from fastapi import Header, HTTPException

from binex.agent_tokens import is_authorized, required_token


async def check_token(authorization: Annotated[str | None, Header()] = None) -> None:
    """Refuse a request without the token, when ``BINEX_AGENT_TOKEN`` is set."""
    token = required_token()
    if token is not None and not is_authorized(authorization, token):
        raise HTTPException(
            401, "Invalid or missing token", headers={"WWW-Authenticate": "Bearer"},
        )
