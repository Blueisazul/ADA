"""
ADA Transport Layer Event Streaming
Provides protocol-agnostic event stream generators using ServiceEventStore as Single Source of Truth.
"""

import time
import json
from typing import Generator, Optional, Dict, Any
from ada.service.runtime import ADAServiceRuntime
from ada.service.events import ServiceEvent, ServiceEventType
from ada.service.contract import ServiceStatus
from ada.transport.errors import TransportError, TransportErrorCode

TERMINAL_EVENT_TYPES = {
    ServiceEventType.PROJECT_COMPLETED,
    ServiceEventType.REQUEST_FAILED,
    ServiceEventType.REQUEST_CANCELLED,
}

class EventStreamGenerator:
    """
    Protocol-agnostic stream generator yielding ServiceEvents for a given request_id.
    Consumes events directly from ADAServiceRuntime / ServiceEventStore.
    """

    def __init__(
        self,
        runtime: ADAServiceRuntime,
        request_id: str,
        after_sequence: Optional[int] = None,
        poll_interval: float = 0.5,
        max_duration: float = 300.0,
    ) -> None:
        self._runtime = runtime
        self._request_id = request_id
        self._last_sequence = after_sequence if after_sequence is not None else 0
        self._poll_interval = poll_interval
        self._max_duration = max_duration

    def stream_events(self) -> Generator[ServiceEvent, None, None]:
        """
        Yields ServiceEvent objects in sequence.
        Handles reconnection via after_sequence.
        Closes cleanly when terminal event is yielded or max_duration is reached.
        """
        status = self._runtime.get_status(self._request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{self._request_id}' not found.",
                status_code=404,
            )

        start_time = time.time()

        while (time.time() - start_time) < self._max_duration:
            events = self._runtime.get_events(self._request_id, after_sequence=self._last_sequence)

            for event in events:
                self._last_sequence = event.sequence
                yield event

                if event.event_type in TERMINAL_EVENT_TYPES:
                    return

            current_status = self._runtime.get_status(self._request_id)
            if current_status in (ServiceStatus.COMPLETED, ServiceStatus.FAILED, ServiceStatus.CANCELLED, ServiceStatus.BLOCKED):
                # Fetch any final events emitted concurrently
                final_events = self._runtime.get_events(self._request_id, after_sequence=self._last_sequence)
                for event in final_events:
                    self._last_sequence = event.sequence
                    yield event
                return

            time.sleep(self._poll_interval)

    def stream_sse_formatted(self) -> Generator[str, None, None]:
        """
        Yields Server-Sent Event (SSE) formatted text blocks:
        event: service_event
        id: <sequence>
        data: <JSON ServiceEvent>
        """
        for event in self.stream_events():
            event_json = json.dumps(event.to_dict(), sort_keys=True)
            sse_frame = (
                f"event: service_event\n"
                f"id: {event.sequence}\n"
                f"data: {event_json}\n\n"
            )
            yield sse_frame
