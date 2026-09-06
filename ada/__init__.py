"""
ADA Core Package
"""

from ada.project import Project, ProjectStatus
from ada.task import Task, TaskStatus
from ada.planner import Planner
from ada.executor import TaskExecutor
from ada.verification import VerificationEngine
from ada.orchestrator import ProjectOrchestrator, OrchestrationResult
from ada.service import (
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
    ServiceEvent,
    ServiceEventType,
    EventSink,
    InMemoryEventSink,
    ServiceError,
    ADAService,
    CONTRACT_VERSION,
    ServiceRequestRegistry,
    ServiceEventStore,
    RuntimeEventSink,
    ADAServiceRuntime,
)

__all__ = [
    "Project",
    "ProjectStatus",
    "Task",
    "TaskStatus",
    "Planner",
    "TaskExecutor",
    "VerificationEngine",
    "ProjectOrchestrator",
    "OrchestrationResult",
    "ServiceRequest",
    "ServiceResponse",
    "ServiceStatus",
    "ServiceEvent",
    "ServiceEventType",
    "EventSink",
    "InMemoryEventSink",
    "ServiceError",
    "ADAService",
    "CONTRACT_VERSION",
    "ServiceRequestRegistry",
    "ServiceEventStore",
    "RuntimeEventSink",
    "ADAServiceRuntime",
]

from ada.transport import (
    EventStreamGenerator,
    TransportError,
    TransportErrorCode,
    TransportRequest,
    TransportResponse,
    TransportAdapter,
    HTTPTransportAdapter,
    HTTPTransportClient,
)

__all__.extend([
    "TransportError",
    "TransportErrorCode",
    "TransportRequest",
    "TransportResponse",
    "EventStreamGenerator",
    "TransportAdapter",
    "HTTPTransportAdapter",
    "HTTPTransportClient",
])
