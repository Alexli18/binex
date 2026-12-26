"""Tests for the gateway API endpoints (stop/process-status).

Starting is tested with a real process: tests/integration/test_ui_gateway_page.py.
"""

from __future__ import annotations

import signal
import subprocess
from unittest.mock import MagicMock

import pytest

import binex.ui.api.gateway as gateway_api


@pytest.fixture(autouse=True)
def _reset_gateway_process():
    gateway_api._gateway_process = None
    yield
    gateway_api._gateway_process = None


def _mock_proc(pid: int = 8421, alive: bool = True) -> MagicMock:
    # spec=Popen catches typo'd method names; pid is an instance attribute
    # (absent from the class spec) and must be assigned explicitly.
    proc = MagicMock(spec=subprocess.Popen)
    proc.pid = pid
    proc.poll.return_value = None if alive else 0
    proc.wait.return_value = 0
    return proc


@pytest.mark.asyncio
async def test_process_status_not_running(client):
    resp = await client.get("/api/v1/gateway/process-status")

    assert resp.status_code == 200
    assert resp.json() == {"running": False, "pid": None}


@pytest.mark.asyncio
async def test_process_status_running(client):
    gateway_api._gateway_process = _mock_proc(pid=8421)

    resp = await client.get("/api/v1/gateway/process-status")

    assert resp.json() == {"running": True, "pid": 8421}


@pytest.mark.asyncio
async def test_stop_without_running_gateway(client):
    resp = await client.post("/api/v1/gateway/stop")

    assert resp.status_code == 200
    assert resp.json() == {"status": "not_running"}


@pytest.mark.asyncio
async def test_stop_sends_sigint_and_waits(client):
    proc = _mock_proc(pid=654)
    gateway_api._gateway_process = proc

    resp = await client.post("/api/v1/gateway/stop")

    assert resp.json() == {"status": "stopped", "pid": 654}
    proc.send_signal.assert_called_once_with(signal.SIGINT)
    proc.wait.assert_called_once_with(timeout=30)
    assert gateway_api._gateway_process is None
