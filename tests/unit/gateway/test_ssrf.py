"""SSRF protection for fetch_url / http_request (issue #59)."""

from __future__ import annotations

import socket
from unittest.mock import patch

import pytest

from binex.tools.builtins import get_builtin
from binex.tools.ssrf import BlockedURLError, validate_url


def _fake_getaddrinfo(host, port=None, *args, **kwargs):
    """Resolve a known public host to a public IP; literal IPs to themselves."""
    ip = {"public.test": "93.184.216.34", "example.com": "93.184.216.34"}.get(host, host)
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]


# ── validate_url ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata
    "http://127.0.0.1:8080/admin",               # loopback
    "http://localhost/",                         # loopback by name
    "http://10.0.0.5/internal",                  # RFC 1918
    "http://192.168.1.1/",                       # RFC 1918
    "http://0.0.0.0/",                           # unspecified
    "http://100.100.100.200/latest/meta-data/",  # Alibaba metadata, 100.64.0.0/10
    "http://100.64.0.1/",                        # Tailscale, carrier NAT
    "http://224.0.0.1/",                         # multicast
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://[64:ff9b::7f00:1]/",                 # NAT64 of 127.0.0.1
    "http://[2002:7f00:1::]/",                   # 6to4 of 127.0.0.1
    "file:///etc/passwd",                        # non-http scheme
])
def test_validate_url_blocks(url):
    with pytest.raises(BlockedURLError):
        validate_url(url)


def test_validate_url_allows_public():
    with patch("socket.getaddrinfo", _fake_getaddrinfo):
        validate_url("https://example.com/")  # must not raise


def test_dns_rebinding_to_private_blocked():
    """A public-looking hostname that resolves to a private IP is blocked."""
    def _resolve_private(host, port=None, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))]

    with patch("socket.getaddrinfo", _resolve_private):
        with pytest.raises(BlockedURLError):
            validate_url("http://sneaky.example.com/")


def test_opt_out_allows_private(monkeypatch):
    monkeypatch.setenv("BINEX_ALLOW_PRIVATE_URLS", "1")
    validate_url("http://127.0.0.1/")  # must not raise


# ── tool integration ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fetch_url_tool_blocks_metadata():
    fetch = get_builtin("fetch_url")
    result = await fetch.callable(url="http://169.254.169.254/latest/meta-data/")
    assert "blocked URL" in result


@pytest.mark.asyncio
async def test_http_request_tool_blocks_localhost():
    http = get_builtin("http_request")
    result = await http.callable(url="http://127.0.0.1:9000/admin", method="GET")
    assert "blocked URL" in result
