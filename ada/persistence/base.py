"""
ADA Persistence Base Contracts and Interfaces (Phase 12.8)
"""

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any
from ada.project import Project
from ada.task import Task
from ada.planner import Plan
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent

SCHEMA_VERSION = 1


class PersistenceError(Exception):
    """Base exception for persistence failures."""
    pass


class IncompatibleSchemaError(PersistenceError):
    """Raised when database schema version is newer than supported by this runtime."""
    pass


class PersistenceCorruptionError(PersistenceError):
    """Raised when database or stored record is corrupted or unparseable."""
    pass


class PersistenceStore(ABC):
    """Abstract interface for ADA local persistence backends."""

    @abstractmethod
    def save_project(self, project: Project) -> None:
        pass

    @abstractmethod
    def load_project(self, project_id: str) -> Optional[Project]:
        pass

    @abstractmethod
    def list_projects(self) -> List[str]:
        pass

    @abstractmethod
    def save_task(self, task: Task) -> None:
        pass

    @abstractmethod
    def load_task(self, task_id: str) -> Optional[Task]:
        pass

    @abstractmethod
    def save_plan(self, plan: Plan) -> None:
        pass

    @abstractmethod
    def load_plan(self, plan_id: str) -> Optional[Plan]:
        pass

    @abstractmethod
    def save_request(self, request: ServiceRequest, owner_principal_id: Optional[str] = None) -> None:
        pass

    @abstractmethod
    def load_request(self, request_id: str) -> Optional[ServiceRequest]:
        pass

    @abstractmethod
    def update_request_status(self, request_id: str, status: ServiceStatus, cancellation_requested: bool = False) -> None:
        pass

    @abstractmethod
    def save_response(self, response: ServiceResponse) -> None:
        pass

    @abstractmethod
    def load_response(self, request_id: str) -> Optional[ServiceResponse]:
        pass

    @abstractmethod
    def save_event(self, event: ServiceEvent) -> None:
        pass

    @abstractmethod
    def load_events(self, request_id: str, after_sequence: Optional[int] = None) -> List[ServiceEvent]:
        pass

    @abstractmethod
    def close(self) -> None:
        pass
