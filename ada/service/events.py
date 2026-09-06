"""
ADA Service Layer Events
Defines event types, event structures, and EventSink interfaces.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Any, Optional, List
import time
import uuid

class ServiceEventType(str, Enum):
    REQUEST_ACCEPTED = "REQUEST_ACCEPTED"
    PLANNING_STARTED = "PLANNING_STARTED"
    PLAN_CREATED = "PLAN_CREATED"
    TASK_STARTED = "TASK_STARTED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_FAILED = "TASK_FAILED"
    VERIFICATION_STARTED = "VERIFICATION_STARTED"
    VERIFICATION_PASSED = "VERIFICATION_PASSED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    PROJECT_COMPLETED = "PROJECT_COMPLETED"
    REQUEST_FAILED = "REQUEST_FAILED"
    REQUEST_CANCEL_REQUESTED = "REQUEST_CANCEL_REQUESTED"
    REQUEST_CANCELLED = "REQUEST_CANCELLED"

@dataclass(frozen=True)
class ServiceEvent:
    event_id: str
    request_id: str
    sequence: int
    event_type: ServiceEventType
    timestamp: str
    project_id: Optional[str] = None
    task_id: Optional[str] = None
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "request_id": self.request_id,
            "sequence": self.sequence,
            "event_type": self.event_type.value if isinstance(self.event_type, ServiceEventType) else str(self.event_type),
            "timestamp": self.timestamp,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "payload": self.payload,
        }

    @classmethod
    def create(
        cls,
        request_id: str,
        sequence: int,
        event_type: ServiceEventType,
        project_id: Optional[str] = None,
        task_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> "ServiceEvent":
        return cls(
            event_id=str(uuid.uuid4()),
            request_id=request_id,
            sequence=sequence,
            event_type=event_type,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            project_id=project_id,
            task_id=task_id,
            payload=payload or {},
        )

class EventSink:
    """Interface for receiving events from ADAService."""
    def emit(self, event: ServiceEvent) -> None:
        raise NotImplementedError

class InMemoryEventSink(EventSink):
    """In-memory collector of ServiceEvents."""
    def __init__(self) -> None:
        self.events: List[ServiceEvent] = []

    def emit(self, event: ServiceEvent) -> None:
        self.events.append(event)

    def get_events(self) -> List[ServiceEvent]:
        return list(self.events)

    def clear(self) -> None:
        self.events.clear()
