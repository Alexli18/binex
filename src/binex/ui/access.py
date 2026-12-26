"""Keep other web sites away from the local web server.

The server has no login: whoever reaches it can run workflows. A web page that
the user happens to visit reaches it too, through their browser, in two ways:

* it sends a request to ``http://localhost:8420`` (the browser adds an ``Origin``);
* its own host name is made to point to 127.0.0.1 (DNS rebinding), so the
  browser takes both for one site. Then ``Host`` holds the foreign name.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Collection
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS_ENV = "BINEX_UI_ALLOWED_HOSTS"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").rstrip(".")
    except ValueError:
        return ""


def _configured_hosts() -> set[str]:
    names = os.environ.get(ALLOWED_HOSTS_ENV, "").split(",")
    return {name.strip().lower() for name in names if name.strip()}


def _host_allowed(host: str) -> bool:
    """Is *host* a name that no foreign site can have?

    An address cannot be rebound, and a name without a dot (``localhost``, a
    container, a machine in the local network) is not one of the public DNS.
    """
    name = _hostname(host)
    if not name:
        return False
    if "." not in name and ":" not in name:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return name.endswith(".localhost") or name in _configured_hosts()
    return True


class SameSiteOnly:
    """Refuse requests that a page of another web site makes."""

    def __init__(self, app: ASGIApp, dev_origins: Collection[str] = ()) -> None:
        self.app = app
        self.dev_origins = frozenset(dev_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (reason := self._refusal(scope)):
            body = {"error": reason, "error_code": "foreign_site"}
            await JSONResponse(body, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _refusal(self, scope: Scope) -> str | None:
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if not _host_allowed(host):
            return (
                f"Binex does not answer under the host name '{_hostname(host)}'. "
                f"If it is yours, add it to {ALLOWED_HOSTS_ENV}."
            )
        origin = headers.get("origin")
        if origin is None or scope["method"] in _SAFE_METHODS or origin in self.dev_origins:
            return None
        netloc = origin.partition("://")[2].lower()
        if netloc == host.lower() or _hostname(netloc) in _configured_hosts():
            return None
        return "This request comes from another web site."


__all__ = ["ALLOWED_HOSTS_ENV", "SameSiteOnly"]
