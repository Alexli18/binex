"""What the web server gives to whom: over real HTTP, with paths sent as typed."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import uvicorn

from binex.ui import server as ui_server

Request = Callable[..., tuple[int, str]]


@pytest.fixture
def request_(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Request]:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("the app")
    (static / "assets" / "app.js").write_text("the script")
    (tmp_path / "static-old").mkdir()
    (tmp_path / "static-old" / "x.txt").write_text("secret")
    (tmp_path / "secret.txt").write_text("secret")
    project = tmp_path / "proj"
    project.mkdir()
    (project / "flow.yaml").write_text("mine")
    (tmp_path / "proj-other").mkdir()
    (tmp_path / "proj-other" / "x.yaml").write_text("secret")
    monkeypatch.chdir(project)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setattr(ui_server, "STATIC_DIR", static)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(ui_server.create_app(), port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.02)

    def send(method: str, path: str, body: str | None = None, **headers: str) -> tuple[int, str]:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        sent = {"Host": f"127.0.0.1:{port}", **{k.capitalize(): v for k, v in headers.items()}}
        if body is not None:
            sent["Content-Type"] = "application/json"
        sent = {name: value.format(port=port) for name, value in sent.items()}
        try:
            connection.request(method, path, body, sent)
            reply = connection.getresponse()
            return reply.status, reply.read().decode()
        finally:
            connection.close()

    yield send
    server.should_exit = True
    thread.join(10)


def test_only_files_of_the_app_are_served(request_: Request, tmp_path: Path) -> None:
    assert request_("GET", "/assets/app.js") == (200, "the script")
    assert request_("GET", "/runs/abc") == (200, "the app")
    for path in (
        f"/{tmp_path}/secret.txt", "/../secret.txt", "/%2e%2e/secret.txt",
        "/..%2fsecret.txt", "/%2e%2e/static-old/x.txt",
    ):
        assert request_("GET", path) == (200, "the app"), path


def test_workflows_stay_in_the_project(request_: Request, tmp_path: Path) -> None:
    assert json.loads(request_("GET", "/api/v1/workflows/flow.yaml")[1])["content"] == "mine"
    assert request_("GET", "/api/v1/workflows/..%2fproj-other%2fx.yaml")[0] == 404
    body = json.dumps({"content": "changed"})
    assert request_("PUT", "/api/v1/workflows/..%2fproj-other%2fnew.yaml", body)[0] == 400
    assert not (tmp_path / "proj-other" / "new.yaml").exists()


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://127.0.0.1:1"])
def test_another_site_cannot_act(request_: Request, origin: str) -> None:
    status, body = request_("POST", "/api/v1/scheduler/stop", origin=origin)
    assert (status, json.loads(body)["error_code"]) == (403, "foreign_site")


def test_the_page_itself_and_scripts_can_act(request_: Request) -> None:
    assert request_("POST", "/api/v1/scheduler/stop", origin="http://127.0.0.1:{port}")[0] == 200
    assert request_("POST", "/api/v1/scheduler/stop")[0] == 200  # curl sends no Origin


def test_a_foreign_host_name_is_refused(
    request_: Request, monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, body = request_("GET", "/api/v1/runs", host="evil.example:{port}")
    assert status == 403
    assert "BINEX_UI_ALLOWED_HOSTS" in body
    for host in ("localhost:{port}", "192.168.1.5:{port}", "[::1]:{port}", "binex-webui:{port}"):
        assert request_("GET", "/api/v1/runs", host=host)[0] == 200, host

    monkeypatch.setenv("BINEX_UI_ALLOWED_HOSTS", "binex.example.com")
    assert request_("GET", "/api/v1/runs", host="binex.example.com")[0] == 200
    assert request_(
        "POST", "/api/v1/scheduler/stop", origin="https://binex.example.com",
    )[0] == 200  # a proxy that ends TLS and changes the Host
