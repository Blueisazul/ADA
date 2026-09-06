from typing import Dict, List, Optional, Any
"""
Service Event Store and Runtime Event Sink (Phase 12.2 / 12.4)
Thread-safe in-memory event storage with sequence monotonicity, incremental querying,
and condition notification for real-time streaming.
"""

import threading
import dataclasses
from ada.service.events import ServiceEvent, EventSink

class ServiceEventStore:
    """
    In-memory store for ServiceEvents with strict sequence ordering per request,
    backed optionally by durable PersistenceStore.
    Thread-safe via RLock and Condition notification for event streaming.
    """

    def __init__(self, persistence_store: Optional[Any] = None) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.persistence_store = persistence_store
        self._events: Dict[str, List[ServiceEvent]] = {}
        self._sequences: Dict[str, int] = {}

    def append(self, event: ServiceEvent) -> int:
        """
        Appends a ServiceEvent to the store.
        Ensures monotonic sequence numbers per request_id.
        Notifies streaming listeners of new event availability.
        Returns the assigned sequence number.
        """
        with self._cond:
            req_id = event.request_id
            if req_id not in self._events:
                self._events[req_id] = []
                self._sequences[req_id] = 0

            next_seq = self._sequences[req_id] + 1
            if event.sequence != next_seq:
                event = dataclasses.replace(event, sequence=next_seq)

            self._sequences[req_id] = next_seq
            self._events[req_id].append(event)

            if self.persistence_store:
                try:
                    self.persistence_store.save_event(event)
                except Exception:
                    pass

            self._cond.notify_all()
            return next_seq

    def get_events(self, request_id: str) -> List[ServiceEvent]:
        """Retrieves all events for a request_id."""
        with self._lock:
            evts = list(self._events.get(request_id, []))
            if not evts and self.persistence_store:
                evts = self.persistence_store.load_events(request_id)
                if evts:
                    self._events[request_id] = list(evts)
                    self._sequences[request_id] = max((e.sequence for e in evts), default=0)
            return evts

    def get_events_after(self, request_id: str, sequence: int) -> List[ServiceEvent]:
        """
        Retrieves events for a request_id with sequence > given sequence.
        Enables incremental streaming polling.
        """
        with self._lock:
            all_evts = self.get_events(request_id)
            return [e for e in all_evts if e.sequence > sequence]

    def wait_for_events(self, request_id: str, after_sequence: int, timeout: float = 1.0) -> List[ServiceEvent]:
        """
        Waits up to timeout seconds for new events with sequence > after_sequence.
        Returns newly available events if any, or empty list on timeout.
        """
        with self._cond:
            events = self.get_events_after(request_id, after_sequence)
            if events:
                return events
            self._cond.wait(timeout=timeout)
            return self.get_events_after(request_id, after_sequence)


class RuntimeEventSink(EventSink):
    """
    EventSink adapter connecting ADAService event emissions to ServiceEventStore.
    """

    def __init__(self, event_store: ServiceEventStore) -> None:
        self._store = event_store

    def emit(self, event: ServiceEvent) -> None:
        """Routes emitted ServiceEvent into ServiceEventStore."""
        self._store.append(event)

    def get_events(self, request_id: str) -> List[ServiceEvent]:
        """Retrieves stored events for request_id."""
        return self._store.get_events(request_id)
