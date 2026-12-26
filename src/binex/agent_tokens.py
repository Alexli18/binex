"""Tokens between Binex and A2A agents, and the key for an external gateway.

``BINEX_AGENT_TOKEN`` is what a reference agent requires. ``BINEX_A2A_TOKENS`` is
what Binex sends, and to whom: one token for every endpoint would also reach
agents that belong to somebody else.

``BINEX_GATEWAY_API_KEY`` goes only to the gateway that the user names on the
command line (``--gateway``), never to an agent.
"""

from __future__ import annotations

import hmac
import os
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}


def required_token() -> str | None:
    """The token a reference agent requires, ``None`` when it is open."""
    return os.environ.get("BINEX_AGENT_TOKEN", "").strip() or None


def is_authorized(authorization: str | None, token: str) -> bool:
    """Whether an ``Authorization`` header carries *token*."""
    scheme, _, given = (authorization or "").partition(" ")
    # Bytes: compare_digest refuses str with non-ASCII characters.
    return scheme.lower() == "bearer" and hmac.compare_digest(
        given.strip().encode(), token.encode(),
    )


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url.strip())
        if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
            return None
        return parts.scheme, parts.hostname, parts.port or _DEFAULT_PORTS[parts.scheme]
    except ValueError:  # not a valid port or IPv6 address
        return None


def endpoint_tokens() -> dict[tuple[str, str, int], str]:
    """``BINEX_A2A_TOKENS`` (``http://host:port=token,…``) by scheme, host and port."""
    tokens = {}
    entries = os.environ.get("BINEX_A2A_TOKENS", "").split(",")
    for number, entry in enumerate(entries, start=1):
        if not entry.strip():
            continue
        url, _, token = entry.partition("=")
        origin = _origin(url)
        if origin is None or not token.strip():
            # The entry itself may be a secret, so it is not repeated here.
            raise ValueError(
                f"BINEX_A2A_TOKENS: entry {number} is not of the form http://host:port=token"
            )
        tokens[origin] = token.strip()
    return tokens


def auth_headers(endpoint: str) -> dict[str, str]:
    """The headers that authorize a request to *endpoint*."""
    tokens = endpoint_tokens()
    origin = _origin(endpoint)
    if origin is None or origin not in tokens:
        return {}
    return {"Authorization": f"Bearer {tokens[origin]}"}


def _gateway_key() -> str:
    return os.environ.get("BINEX_GATEWAY_API_KEY", "").strip()


def gateway_headers() -> dict[str, str]:
    """The headers that authorize a request to an external gateway."""
    key = _gateway_key()
    return {"X-API-Key": key} if key else {}


def gateway_refusal(gateway_url: str) -> str:
    """What to tell the user when the gateway answers 401."""
    if _gateway_key():
        return f"Gateway at {gateway_url} rejected the API key in BINEX_GATEWAY_API_KEY"
    return f"Gateway at {gateway_url} requires an API key: set BINEX_GATEWAY_API_KEY"
