"""Judge calibrations started over the web API (#201): real server app, real store,
real LiteLLM against a local OpenAI-compatible server."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import binex.eval.calibration as calibration
from binex.ui.server import create_app
from tests.integration.openai_server import OpenAIServer

API = "/api/v1/eval"


@pytest.fixture
def judge(monkeypatch: pytest.MonkeyPatch) -> Iterator[OpenAIServer]:
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "test")
    server = OpenAIServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    with TestClient(create_app()) as client:  # one event loop, with startup and shutdown
        yield client


def _write(url: str, *, items: int = 6, options: str = "") -> Path:
    path = Path("polite.yaml")
    rows = "".join(f"  - {{id: i{n}, output: thanks {n}, label: pass}}\n" for n in range(items))
    path.write_text(
        "name: polite\n"
        "judge: {judge: polite, judge_model: nvidia_nim/judge, "
        f"judge_options: {{api_base: '{url}'{options}}}}}\n"
        f"items:\n{rows}  - {{id: held, output: bye, label: fail, split: test}}\n"
    )
    return path


def _estimate(client: TestClient, **over: str) -> Any:
    return client.post(f"{API}/calibration-estimate", json={"file": "polite.yaml", **over})


def _start(client: TestClient, **over: str) -> Any:
    body = {"file": "polite.yaml", "file_hash": _estimate(client).json()["file_hash"], **over}
    return client.post(f"{API}/calibration-jobs", json=body)


def _job(client: TestClient, job_id: str) -> dict[str, Any]:
    jobs = client.get(f"{API}/calibration-jobs").json()["jobs"]
    return next(j for j in jobs if j["id"] == job_id)


def _wait(client: TestClient, job_id: str, *states: str) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while (job := _job(client, job_id))["status"] not in states:
        assert time.monotonic() < deadline, job
        time.sleep(0.02)
    return job


def _reports(client: TestClient) -> list[dict[str, Any]]:
    return client.get(f"{API}/calibrations").json()["calibrations"]


class _Hold:
    """Lets the first *free* judge calls through and holds the others."""

    def __init__(self, free: int) -> None:
        self.free = free
        self.release = threading.Event()

    def __call__(self, n: int, body: dict[str, Any]) -> tuple[str, str]:
        if n > self.free:
            self.release.wait(20)
        return "PASS: ok", "stop"


def test_estimate_then_start_then_report(client: TestClient, judge: OpenAIServer) -> None:
    _write(judge.url, options=", rpm: 6000")
    listed = client.get(f"{API}/calibration-files").json()["files"]
    assert listed == [{"file": "polite.yaml", "name": "polite", "items": {"dev": 6, "test": 1}}]

    est = _estimate(client).json()
    assert (est["calls"], est["cost"]) == (6, None)  # no known price: not $0
    assert est["min_minutes"] == pytest.approx(5 / 6000)
    assert judge.bodies == []  # an estimate costs nothing

    started = _start(client)
    assert started.status_code == 202, started.text
    job = _wait(client, started.json()["id"], "completed")
    assert (job["judged"], job["total"], job["error"]) == (6, 6, None)
    assert len(judge.bodies) == 6

    (row,) = _reports(client)
    assert row["id"] == job["report_id"]
    report = client.get(f"{API}/calibrations/{row['id']}").json()
    assert report["agreement"] == 1.0
    assert report["file_changed"] is False
    assert "planned" not in report


def test_stop_keeps_what_was_paid_for(client: TestClient, judge: OpenAIServer) -> None:
    judge.reply = hold = _Hold(free=1)
    _write(judge.url, items=20)
    job_id = _start(client).json()["id"]
    deadline = time.monotonic() + 20
    while len(judge.bodies) < 5:  # one answered, four (the parallel limit) under way
        assert time.monotonic() < deadline
        time.sleep(0.02)

    assert client.post(f"{API}/calibration-jobs/{job_id}/stop").json()["status"] == "stopping"
    hold.release.set()
    job = _wait(client, job_id, "stopped")

    assert len(judge.bodies) == 5  # nothing was asked after the stop
    assert job["judged"] == 5  # and every call made is in the report
    report = client.get(f"{API}/calibrations/{job['report_id']}").json()
    assert (report["total"], report["planned"], report["spend"]["calls"]) == (5, 20, 5)


def test_stop_does_not_wait_for_a_judge_that_hangs(
    client: TestClient, judge: OpenAIServer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(calibration, "STOP_GRACE_SECONDS", 0.2)
    judge.reply = hold = _Hold(free=0)
    _write(judge.url)
    job_id = _start(client).json()["id"]
    try:
        while not judge.bodies:
            time.sleep(0.02)
        client.post(f"{API}/calibration-jobs/{job_id}/stop")
        job = _wait(client, job_id, "stopped")
    finally:
        hold.release.set()
    assert (job["judged"], job["report_id"]) == (0, None)
    assert _reports(client) == []


def test_server_shutdown_stores_the_report(
    tmp_path: Path, judge: OpenAIServer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINEX_STORE_PATH", str(tmp_path / "store"))
    monkeypatch.setattr(calibration, "STOP_GRACE_SECONDS", 0.2)
    judge.reply = hold = _Hold(free=2)
    _write(judge.url)
    try:
        with TestClient(create_app()) as client:
            job_id = _start(client).json()["id"]
            deadline = time.monotonic() + 20
            while _job(client, job_id)["judged"] < 2:
                assert time.monotonic() < deadline
                time.sleep(0.02)
    finally:
        hold.release.set()
    with TestClient(create_app()) as client:
        (row,) = _reports(client)
        assert row["total"] == 2


def test_one_calibration_of_a_file_at_a_time(client: TestClient, judge: OpenAIServer) -> None:
    judge.reply = hold = _Hold(free=0)
    _write(judge.url)
    first = _start(client).json()
    try:
        again = _start(client, file="./polite.yaml")  # the same file, written differently
        assert (again.status_code, again.json()["error_code"]) == (409, "calibration_running")
    finally:
        hold.release.set()
    _wait(client, first["id"], "completed")
    second = _start(client)
    assert second.status_code == 202
    _wait(client, second.json()["id"], "completed")


def test_start_needs_the_estimated_file(client: TestClient, judge: OpenAIServer) -> None:
    path = _write(judge.url)
    digest = _estimate(client).json()["file_hash"]
    path.write_text(path.read_text() + "  - {id: more, output: x, label: pass}\n")
    reply = _start(client, file_hash=digest)
    assert (reply.status_code, reply.json()["error_code"]) == (409, "calibration_file_changed")
    assert judge.bodies == []


def test_a_report_that_cannot_be_stored_is_an_error(
    client: TestClient, judge: OpenAIServer,
) -> None:
    _write(judge.url)
    with patch(
        "binex.stores.backends.sqlite.SqliteExecutionStore.save_calibration_report",
        side_effect=OSError("disk full"),
    ):
        job = _wait(client, _start(client).json()["id"], "failed")
    assert "disk full" in job["error"]
    assert "6 of 6 items had been judged" in job["error"]


def test_unusable_files(client: TestClient, tmp_path: Path, judge: OpenAIServer) -> None:
    _write(judge.url)
    Path("broken.yaml").write_text("name: b\njudge: 1\nitems: []\n")
    Path("notyaml.yaml").write_text("judge: [\nitems: x\n")
    Path("flow.yaml").write_text("name: w\nnodes: {}\n")
    (tmp_path / "outside.yaml").write_text(Path("polite.yaml").read_text())

    files = {f["file"]: f for f in client.get(f"{API}/calibration-files").json()["files"]}
    assert set(files) == {"polite.yaml", "broken.yaml", "notyaml.yaml"}
    assert "judge must be a mapping" in files["broken.yaml"]["error"]
    assert "cannot be read" in files["notyaml.yaml"]["error"]

    for file, status in (
        ("../outside.yaml", 404), (str(tmp_path / "outside.yaml"), 404), ("none.yaml", 404),
        ("broken.yaml", 422), ("notyaml.yaml", 422),
    ):
        assert _estimate(client, file=file).status_code == status, file
    assert client.post(f"{API}/calibration-jobs/none/stop").status_code == 404
