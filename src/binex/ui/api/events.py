"""SSE event streaming for Binex Web UI."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/runs", tags=["events"])


TERMINAL_EVENTS = ("run:completed", "run:cancelled")
PROMPT_EVENTS = ("human:prompt_needed", "cao:waiting_input")


class EventBus:
    """Pub/sub event bus for real-time run events.

    Events of recent runs are kept and replayed to a new subscriber: a run
    starts before the browser has opened its live page, and a page reload must
    not lose a prompt that is still waiting (#182). Every event gets an ``id``,
    so a reconnecting client can drop the ones it has already seen.
    """

    MAX_RUNS_KEPT = 50

    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}
        self._history: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._last_id: dict[str, int] = {}

    def _replayable(self, run_id: str) -> list[dict[str, Any]]:
        """Kept events, without prompts whose node has moved on since."""
        history = self._history.get(run_id, [])
        result = []
        for i, event in enumerate(history):
            if event.get("type") in PROMPT_EVENTS and any(
                later.get("node_id") == event.get("node_id")
                or later.get("type") in TERMINAL_EVENTS
                for later in history[i + 1:]
            ):
                continue
            result.append(event)
        return result

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        """Create a subscription queue, filled with the run's events so far."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        for event in self._replayable(run_id):
            queue.put_nowait(event)
        self._subscribers.setdefault(run_id, []).append(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a subscription queue."""
        if run_id in self._subscribers:
            self._subscribers[run_id] = [
                q for q in self._subscribers[run_id] if q is not queue
            ]

    async def publish(self, run_id: str, event: dict[str, Any]) -> None:
        """Publish an event to all subscribers of a run, and keep it."""
        event_id = self._last_id.get(run_id, 0) + 1
        self._last_id[run_id] = event_id
        event = {**event, "id": event_id}
        if event.get("type") != "node:progress":  # frequent, and only the last matters
            self._history.setdefault(run_id, []).append(event)
            self._history.move_to_end(run_id)
            self._forget_old_runs()
        for queue in self._subscribers.get(run_id, []):
            await queue.put(event)

    def _forget_old_runs(self) -> None:
        """Drop the oldest finished runs; a run still going keeps its events."""
        excess = len(self._history) - self.MAX_RUNS_KEPT
        if excess <= 0:
            return
        finished = [
            rid for rid, events in self._history.items()
            if events[-1].get("type") in TERMINAL_EVENTS
        ]
        for rid in finished[:excess]:
            del self._history[rid]
            self._last_id.pop(rid, None)


event_bus = EventBus()  # module-level singleton


@router.get("/{run_id}/events")
async def stream_events(run_id: str) -> StreamingResponse:
    """Stream SSE events for a workflow run."""
    queue = event_bus.subscribe(run_id)

    async def generate() -> AsyncIterator[str]:
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    # Send keepalive comment to detect broken connections
                    yield ": keepalive\n\n"
                    continue
                except asyncio.CancelledError:
                    break
                event_type = event.get("type", "message")
                data = json.dumps(event)
                frame_id = f"id: {event['id']}\n" if "id" in event else ""
                yield f"{frame_id}event: {event_type}\ndata: {data}\n\n"
                if event_type in TERMINAL_EVENTS:
                    break
        finally:
            event_bus.unsubscribe(run_id, queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
