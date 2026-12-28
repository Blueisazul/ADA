"""
Asyncio SSE & WebSocket event streaming bridge for ADA Developer Studio (Phase 2.2).
Bridges synchronous JobRunner sequenced events into per-client asyncio.Queues
with `after_sequence` / `Last-Event-ID` SQLite replay.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Dict, Optional

from ada.core.jobs import JobRunner
from ada.events.models import Event
from ada.events.types import EventType


def serialize_event(sequence: int, event: Event) -> Dict[str, Any]:
    return {
        "sequence": int(sequence),
        "event_id": event.event_id,
        "session_id": event.session_id,
        "type": event.type.value if isinstance(event.type, EventType) else str(event.type),
        "payload": dict(event.payload or {}),
        "timestamp": float(event.timestamp),
    }


def format_sse_frame(item: Dict[str, Any]) -> str:
    seq = item.get("sequence", 0)
    ev_type = item.get("type", "message")
    data = json.dumps(item, default=str, ensure_ascii=False)
    return f"id: {seq}\nevent: {ev_type}\ndata: {data}\n\n"


async def iter_session_events(
    job_runner: JobRunner,
    session_id: str,
    after_sequence: int = 0,
    heartbeat_seconds: float = 15.0,
    once: bool = False,
) -> AsyncIterator[Dict[str, Any]]:
    """
    Async generator yielding sequenced session events:
    1. Replays all persisted events with sequence > after_sequence from SQLite.
    2. If `once=True`, stops after replaying persisted events (deterministic snapshot).
    3. Otherwise streams live events via JobRunner.subscribe_sequenced() without gaps/duplicates.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=1024)
    last_sent = int(after_sequence)

    def _on_live(seq: int, event: Event) -> None:
        item = serialize_event(seq, event)
        def _put() -> None:
            if not queue.full():
                queue.put_nowait(item)
        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:
            pass

    sub_id: Optional[str] = None
    if not once:
        sub_id = job_runner.subscribe_sequenced(_on_live, session_id=session_id)

    try:
        # Step 1: replay persisted backlog
        backlog = job_runner.get_events(session_id=session_id, after_sequence=last_sent, limit=1000)
        for item in backlog:
            seq = int(item["sequence"])
            if seq > last_sent:
                last_sent = seq
                yield item

        if once:
            return

        # Step 2: live stream with deduplication by sequence
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except asyncio.TimeoutError:
                yield {"heartbeat": True, "sequence": last_sent}
                continue
            seq = int(item["sequence"])
            if seq > last_sent:
                last_sent = seq
                yield item
    finally:
        if sub_id is not None:
            job_runner.unsubscribe_sequenced(sub_id)
