"""SSRF protection for the HTTP built-in tools.

``fetch_url`` / ``http_request`` fetch whatever URL the model produces. On a
laptop that's low risk, but Binex also ships a gateway and a cron scheduler that
run on servers — where an LLM-controlled HTTP client can reach cloud metadata
endpoints (169.254.169.254), localhost admin panels, and internal services.

This module resolves a URL's host once, rejects every address that is not public
and connects to the address it has checked, on every redirect hop. A second lookup
could give another answer than the first (DNS rebinding). See issue #59.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from typing import TYPE_CHECKING
from urllib.parse import urljoin

if TYPE_CHECKING:
    import httpx

MAX_REDIRECTS = 5


class BlockedURLError(Exception):
    """Raised when a URL is disallowed by the SSRF policy."""


def _ip_is_blocked(ip: str) -> bool:
    """True for every address that is not public, e.g. a private or a shared one."""
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address):
        inner = addr.ipv4_mapped or addr.sixtofour
        if inner is not None and _ip_is_blocked(str(inner)):
            return True
    return (
        # Also 100.64.0.0/10: Tailscale, metadata of Alibaba Cloud (100.100.100.200)
        not addr.is_global
        or addr.is_reserved    # 64:ff9b::/96 leads to any IPv4 address
        or addr.is_multicast
    )


def _private_urls_allowed() -> bool:
    return os.environ.get("BINEX_ALLOW_PRIVATE_URLS") == "1"


def public_addresses(url: str) -> list[str]:
    """The addresses of the URL's host, IPv4 first. Raises if one is not public."""
    import httpx

    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise BlockedURLError(f"invalid URL: {exc}") from exc
    if parsed.scheme not in ("http", "https"):
        raise BlockedURLError(f"URL scheme '{parsed.scheme}' is not allowed")
    host = parsed.raw_host.decode("ascii").strip("[]")
    if not host:
        raise BlockedURLError("URL has no host")

    try:
        infos = socket.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise BlockedURLError(f"cannot resolve host '{host}': {exc}") from exc

    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    for ip in addresses:
        if _ip_is_blocked(ip):
            raise BlockedURLError(
                f"host '{host}' resolves to blocked address {ip} "
                f"(not a public one). Set BINEX_ALLOW_PRIVATE_URLS=1 "
                f"to allow local requests."
            )
    if not addresses:
        raise BlockedURLError(f"host '{host}' has no address")
    return sorted(addresses, key=lambda ip: ":" in ip)


def validate_url(url: str) -> None:
    """Raise BlockedURLError if the URL targets a non-public address.

    Skipped when ``BINEX_ALLOW_PRIVATE_URLS=1`` (opt-in for legitimate local use).
    """
    if not _private_urls_allowed():
        public_addresses(url)


async def _send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
    """Send *request* to an address of its host that was checked."""
    import httpx

    if _private_urls_allowed():
        return await client.send(request)
    addresses = await asyncio.to_thread(public_addresses, str(request.url))
    unreachable: httpx.TransportError | None = None
    for ip in addresses:
        pinned = httpx.Request(
            request.method, request.url.copy_with(host=ip),
            headers=request.headers,  # with the Host of the URL
            content=request.content,
            # The certificate must be that of the host, not of the address
            extensions={
                **request.extensions, "sni_hostname": request.url.raw_host.decode("ascii"),
            },
        )
        try:
            response = await client.send(pinned)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            unreachable = exc
            continue
        response.request = request
        return response
    assert unreachable is not None  # public_addresses never returns an empty list
    raise unreachable


async def guarded_fetch(
    method: str,
    url: str,
    *,
    content: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30,
    max_redirects: int = MAX_REDIRECTS,
) -> httpx.Response:
    """Perform an HTTP request, checking the address on every redirect hop.

    Redirects are followed manually (httpx auto-redirects are disabled) so each
    hop's destination is checked — a public URL can't 302 into the metadata
    service.
    """
    import httpx

    # Kept here: the client only sees addresses, which several hosts can share
    cookies = httpx.Cookies()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        current = url
        current_method = method
        current_content = content
        for _ in range(max_redirects + 1):
            client.cookies.clear()
            try:
                request = client.build_request(
                    current_method, current, content=current_content or None, headers=headers,
                )
            except httpx.InvalidURL as exc:
                raise BlockedURLError(f"invalid URL: {exc}") from exc
            cookies.set_cookie_header(request)
            resp = await _send(client, request)
            cookies.extract_cookies(resp)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    return resp
                current = urljoin(current, location)
                # 303 (and commonly 301/302) redirect to GET without a body.
                if resp.status_code in (301, 302, 303):
                    current_method = "GET"
                    current_content = None
                continue
            return resp
    raise BlockedURLError(f"too many redirects (>{max_redirects})")
