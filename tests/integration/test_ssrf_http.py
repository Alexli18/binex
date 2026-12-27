"""The HTTP tools against real servers: which address do they really connect to?

The only faked parts are DNS and that 127.0.0.1 counts as public in some tests.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from binex.tools import ssrf
from binex.tools.builtins import fetch_url, http_request

PUBLIC = "93.184.216.34"


class Site:
    """A web server on 127.0.0.1 that records its requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str, str]] = []  # method, path, Host, Cookie
        self.answers: dict[str, tuple[int, dict[str, str]]] = {}
        site = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.requests.append((
                    self.command, self.path, self.headers["Host"], self.headers["Cookie"] or "",
                ))
                status, headers = site.answers.get(self.path, (200, {}))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "6")
                self.end_headers()
                self.wfile.write(b"SECRET")

            do_GET = do_POST = _answer  # noqa: N815

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    monkeypatch.delenv("BINEX_ALLOW_PRIVATE_URLS", raising=False)
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    server = Site()
    yield server
    server.close()


def _dns(monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[list[str]]]) -> list[str]:
    """Each lookup of a name takes its next answer, the last one stays."""
    lookups: list[str] = []
    real = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name not in answers:
            return real(host, port, *args, **kwargs)
        lookups.append(name)
        left = answers[name]
        ips = left.pop(0) if len(left) > 1 else left[0]
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
             (ip, port or 0, 0, 0) if ":" in ip else (ip, port or 0))
            for ip in ips
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return lookups


def _loopback_is_public(monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = ssrf._ip_is_blocked
    monkeypatch.setattr(ssrf, "_ip_is_blocked", lambda ip: ip != "127.0.0.1" and blocked(ip))


@pytest.mark.asyncio
async def test_a_second_dns_answer_is_never_used(
    site: Site, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups = _dns(monkeypatch, {"rebind.test": [[PUBLIC], ["127.0.0.1"]]})
    connected: list[str] = []

    send = httpx.AsyncHTTPTransport.handle_async_request

    async def no_internet(self, request):
        connected.append(request.url.host)
        if request.url.host == PUBLIC:
            raise httpx.ConnectError("no internet in tests")
        return await send(self, request)

    monkeypatch.setattr("httpx.AsyncHTTPTransport.handle_async_request", no_internet)
    answer = await fetch_url(f"http://rebind.test:{site.port}/")
    assert "SECRET" not in answer
    assert site.requests == []
    assert lookups == ["rebind.test"]
    assert connected == [PUBLIC]


@pytest.mark.asyncio
async def test_a_name_with_one_private_address_is_refused(
    site: Site, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _dns(monkeypatch, {"mixed.test": [[PUBLIC, "127.0.0.1"]]})
    assert "blocked URL" in await fetch_url(f"http://mixed.test:{site.port}/")
    assert site.requests == []


@pytest.mark.asyncio
async def test_the_site_sees_its_own_name_cookies_and_method(
    site: Site, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _loopback_is_public(monkeypatch)
    _dns(monkeypatch, {"a.test": [["127.0.0.1"]], "b.test": [["127.0.0.1"]]})
    a, b = f"a.test:{site.port}", f"b.test:{site.port}"
    site.answers = {
        "/start": (302, {"Set-Cookie": "id=1; Path=/", "Location": "/next"}),
        "/next": (307, {"Location": f"http://{b}/end"}),
    }
    assert await http_request(f"http://{a}/start", "POST", "{}") == "HTTP 200\nSECRET"
    assert site.requests == [
        ("POST", "/start", a, ""), ("GET", "/next", a, "id=1"), ("GET", "/end", b, ""),
    ]


@pytest.mark.asyncio
async def test_a_redirect_to_a_private_address_is_refused(
    site: Site, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _loopback_is_public(monkeypatch)
    _dns(monkeypatch, {"a.test": [["127.0.0.1"]], "inside.test": [["10.0.0.5"]]})
    site.answers = {"/": (302, {"Location": "http://inside.test/"})}
    assert "blocked URL" in await fetch_url(f"http://a.test:{site.port}/")


@pytest.mark.asyncio
async def test_the_next_address_is_tried(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssrf, "_ip_is_blocked", lambda ip: False)
    _dns(monkeypatch, {"two.test": [["::1", "127.0.0.1"]]})
    monkeypatch.setattr(ssrf, "sorted", lambda ips, key: ips, raising=False)  # ::1 first
    assert await fetch_url(f"http://two.test:{site.port}/") == "SECRET"


@pytest.mark.asyncio
async def test_an_error_names_the_url_not_the_address(
    site: Site, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _loopback_is_public(monkeypatch)
    _dns(monkeypatch, {"a.test": [["127.0.0.1"]]})
    site.answers = {"/": (404, {})}
    answer = await fetch_url(f"http://a.test:{site.port}/")
    assert "404" in answer and "127.0.0.1" not in answer


@pytest.mark.asyncio
async def test_private_urls_can_be_allowed(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINEX_ALLOW_PRIVATE_URLS", "1")
    assert await fetch_url(f"http://localhost:{site.port}/") == "SECRET"
