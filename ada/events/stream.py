"""
ADA 0.4 Synchronous In-Memory EventStream.
Thread-safe, deterministic, session-isolated pub/sub event bus.
"""

from dataclasses import dataclass
import logging
from typing import Any, Callable, Dict, List, Optional, Set
import uuid

from ada.events.models import Event

logger = logging.getLogger("ada.events")


@dataclass(frozen=True)
class SubscriptionHandle:
    """Opaque handle returned when subscribing to EventStream."""
    subscription_id: str
    session_id: Optional[str]
    callback: Callable[[Event], None]


class EventStream:
    """
    Synchronous, in-memory Pub/Sub event bus for ADA 0.4.
    Supports multi-subscriber registration, session isolation, global subscriptions,
    and subscriber exception isolation.
    """

    def __init__(self) -> None:
        self._subscribers: List[SubscriptionHandle] = []
        import threading
        self._lock = threading.Lock()

    def subscribe(
        self,
        callback: Callable[[Event], None],
        session_id: Optional[str] = None,
    ) -> SubscriptionHandle:
        """Registers a callback for events matching session_id, or all events if session_id=None."""
        with self._lock:
            sub_id = f"sub_{len(self._subscribers) + 1}_{uuid.uuid4().hex[:8]}"
            handle = SubscriptionHandle(
                subscription_id=sub_id,
                session_id=session_id,
                callback=callback,
            )
            self._subscribers.append(handle)
            return handle

    def unsubscribe(self, handle: SubscriptionHandle) -> None:
        """Unregisters a subscription handle."""
        if handle is None:
            return
        with self._lock:
            self._subscribers = [s for s in self._subscribers if s.subscription_id != handle.subscription_id]

    def publish(self, event: Event) -> None:
        """Publishes an Event to all eligible subscribers in FIFO order."""
        with self._lock:
            eligible = [
                s for s in self._subscribers
                if s.session_id is None or s.session_id == event.session_id
            ]
        for handle in eligible:
            try:
                handle.callback(event)
            except Exception as error:
                logger.error(f"EventStream subscriber failure [{handle.subscription_id}]: {error}", exc_info=True)

    def clear(self) -> None:
        """Clears all subscribers."""
        with self._lock:
            self._subscribers.clear()
