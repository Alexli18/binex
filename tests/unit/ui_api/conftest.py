"""Shared fixtures for Web UI API tests.

Every test in this package talks to the FastAPI app through
httpx.ASGITransport; the canonical ``app``/``client``/``stores`` trio
lives here. A test file may still define its own fixture with the same
name to override locally.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from binex.stores.backends.memory import InMemoryArtifactStore, InMemoryExecutionStore
from binex.ui.server import create_app


@pytest.fixture
def stores():
    exec_store = InMemoryExecutionStore()
    art_store = InMemoryArtifactStore()
    return exec_store, art_store


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def wait_for_run(run_id: str) -> None:
    """Wait for a run that the API started in the background."""
    from binex.ui.run_tasks import run_tasks

    async with asyncio.timeout(10):
        while run_tasks.owns(run_id):
            await asyncio.sleep(0.01)
