"""
ADA Service Package (Phase 12.1 / 12.2 / 12.6)
Exports Service Contract, Events, EventStore, Registry, Runtime, ADAService, and CancellationSignal.
"""

from ada.service.contract import (
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
    CONTRACT_VERSION,
)
from ada.service.events import ServiceEvent, ServiceEventType, EventSink, InMemoryEventSink
from ada.service.event_store import ServiceEventStore, RuntimeEventSink
from ada.service.registry import ServiceRequestRegistry
from ada.service.runtime import ADAServiceRuntime
from ada.service.service import ADAService
from ada.service.cancellation import CancellationSignal
from ada.service.errors import ServiceError, ServiceErrorCategory

__all__ = [
    "ServiceRequest",
    "ServiceResponse",
    "ServiceStatus",
    "CONTRACT_VERSION",
    "ServiceEvent",
    "ServiceEventType",
    "EventSink",
    "InMemoryEventSink",
    "ServiceEventStore",
    "RuntimeEventSink",
    "ServiceRequestRegistry",
    "ADAServiceRuntime",
    "ADAService",
    "CancellationSignal",
    "ServiceError",
    "ServiceErrorCategory",
]

from ada.persistence import (
    PersistenceStore,
    SQLitePersistenceStore,
    PersistenceError,
    IncompatibleSchemaError,
    PersistenceCorruptionError,
    SCHEMA_VERSION,
)
