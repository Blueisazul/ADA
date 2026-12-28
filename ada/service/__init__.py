# DEPRECATED (ADA 0.2/0.3 legacy service stack): retained until Phase 2 HTTP/WS API replaces it.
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
from ada.service.runtime import ADAServiceRuntime, OrchestratorConfig, ProjectOrchestrator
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
    "OrchestratorConfig",
    "ProjectOrchestrator",
    "ADAServiceRuntime",
    "ADAService",
    "CancellationSignal",
    "ServiceError",
    "ServiceErrorCategory",
]
