"""Keep web pages away from local servers that only programs talk to.

The collector, the gateway and the reference agents have no use for a browser,
but a page that the user visits can make it send them a POST request. A browser
always adds ``Origin`` to that, also under a rebound host name; OpenTelemetry
exporters, Binex and other HTTP clients never do.
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class RefuseBrowsers:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and "origin" in Headers(scope=scope):
            body = {"error": "This server does not take requests from web pages."}
            await JSONResponse(body, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


__all__ = ["RefuseBrowsers"]
