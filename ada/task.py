"""
Task Model for ADA (Phase 11.2).

Defines the core domain models for tasks within ADA Projects:
- TaskStatus: Explicit lifecycle states and transition rules for tasks.
- TaskPriority: Priority levels for tasks.
- Task: Aggregate entity representing an actionable unit of work, its dependencies,
  status transitions, component ownership, and metadata.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Union
import uuid

if TYPE_CHECKING:
    from ada.project import Project


class TaskStatus(Enum):
    """Explicit lifecycle states for ADA tasks."""
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    BLOCKED = "BLOCKED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @classmethod
    def from_str(cls, value: Union[str, TaskStatus]) -> TaskStatus:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"Status must be a string or TaskStatus enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [s.value for s in cls]
            raise ValueError(f"Invalid TaskStatus: '{value}'. Allowed statuses: {allowed}") from None


# Allowed state transitions: Source -> Allowed Targets
_VALID_TRANSITIONS: Dict[TaskStatus, Set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.READY, TaskStatus.CANCELLED, TaskStatus.BLOCKED},
    TaskStatus.READY: {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.RUNNING: {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED},
    TaskStatus.BLOCKED: {TaskStatus.READY, TaskStatus.CANCELLED},
    TaskStatus.FAILED: {TaskStatus.READY, TaskStatus.CANCELLED},
    TaskStatus.COMPLETED: set(),
    TaskStatus.CANCELLED: set(),
}


class TaskPriority(Enum):
    """Priority levels for ADA tasks."""
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @classmethod
    def from_str(cls, value: Union[str, TaskPriority]) -> TaskPriority:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"Priority must be a string or TaskPriority enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [p.value for p in cls]
            raise ValueError(f"Invalid TaskPriority: '{value}'. Allowed priorities: {allowed}") from None


class Task:
    """
    Represents a unit of work bound to a Project.
    """

    def __init__(
        self,
        task_id: str,
        project_id: str,
        title: str,
        description: str = "",
        status: Union[str, TaskStatus] = TaskStatus.PENDING,
        priority: Union[str, TaskPriority] = TaskPriority.NORMAL,
        dependencies: Optional[Union[Set[str], List[str]]] = None,
        component_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> None:
        if not task_id or not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id cannot be empty")
        if not project_id or not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id cannot be empty")
        if not title or not isinstance(title, str) or not title.strip():
            raise ValueError("Task title cannot be empty")

        now_iso = datetime.now(timezone.utc).isoformat()

        self._task_id: str = task_id.strip()
        self._project_id: str = project_id.strip()
        self._created_at: str = created_at or now_iso

        self._title: str = title.strip()
        self._description: str = description or ""
        self._status: TaskStatus = TaskStatus.from_str(status)
        self._priority: TaskPriority = TaskPriority.from_str(priority)
        self._component_id: Optional[str] = component_id.strip() if component_id else None
        self._metadata: Dict[str, Any] = dict(metadata or {})
        self._updated_at: str = updated_at or self._created_at

        self._dependencies: Set[str] = set()
        self._project = None
        if dependencies:
            for dep in dependencies:
                self.add_dependency(dep, _touch=False)

        self._project: Optional[Project] = None

    # Immutable identity properties
    @property
    def task_id(self) -> str:
        return self._task_id

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def created_at(self) -> str:
        return self._created_at

    # Mutable operational properties
    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("Task title cannot be empty")
        self._title = value.strip()
        self._touch()

    @property
    def description(self) -> str:
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        self._description = value or ""
        self._touch()

    @property
    def status(self) -> TaskStatus:
        return self._status

    @property
    def priority(self) -> TaskPriority:
        return self._priority

    @priority.setter
    def priority(self, value: Union[str, TaskPriority]) -> None:
        self._priority = TaskPriority.from_str(value)
        self._touch()

    @property
    def dependencies(self) -> Tuple[str, ...]:
        return tuple(sorted(self._dependencies))

    @property
    def component_id(self) -> Optional[str]:
        return self._component_id

    @component_id.setter
    def component_id(self, value: Optional[str]) -> None:
        val = value.strip() if value else None
        if self._project and val:
            if not self._project.get_component(val):
                raise ValueError(f"Component '{val}' does not exist in project '{self._project_id}'")
        self._component_id = val
        self._touch()

    @property
    def metadata(self) -> Dict[str, Any]:
        return dict(self._metadata)

    @property
    def updated_at(self) -> str:
        return self._updated_at

    def _touch(self) -> None:
        self._updated_at = datetime.now(timezone.utc).isoformat()

    def set_status(self, target_status: Union[str, TaskStatus]) -> None:
        """
        Updates task status enforcing valid transition rules.
        """
        new_status = TaskStatus.from_str(target_status)
        if new_status == self._status:
            return

        allowed = _VALID_TRANSITIONS.get(self._status, set())
        if new_status not in allowed:
            raise ValueError(
                f"Invalid status transition for task '{self._task_id}': "
                f"cannot move from {self._status.value} to {new_status.value}"
            )

        self._status = new_status
        self._touch()

    def add_dependency(self, dependency_task_id: str, _touch: bool = True) -> None:
        """
        Adds a dependency task_id to this task.
        Prevents self-dependencies and graph cycles if associated with a project.
        """
        if not dependency_task_id or not isinstance(dependency_task_id, str) or not dependency_task_id.strip():
            raise ValueError("dependency_task_id cannot be empty")

        dep_id = dependency_task_id.strip()
        if dep_id == self._task_id:
            raise ValueError(f"Task '{self._task_id}' cannot depend on itself")

        if dep_id in self._dependencies:
            return

        if self._project:
            self._project._validate_task_dependency(self._task_id, dep_id)

        self._dependencies.add(dep_id)
        if _touch:
            self._touch()

    def remove_dependency(self, dependency_task_id: str) -> None:
        """Removes a dependency from this task."""
        if dependency_task_id in self._dependencies:
            self._dependencies.remove(dependency_task_id)
            self._touch()

    def update_metadata(self, key: str, value: Any) -> None:
        """Updates or sets a key in task metadata."""
        if not key or not isinstance(key, str):
            raise ValueError("Metadata key must be a non-empty string")
        self._metadata[key] = value
        self._touch()

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the task to a JSON-compatible dictionary."""
        return {
            "task_id": self._task_id,
            "project_id": self._project_id,
            "title": self._title,
            "description": self._description,
            "status": self._status.value,
            "priority": self._priority.value,
            "dependencies": sorted(list(self._dependencies)),
            "component_id": self._component_id,
            "metadata": dict(self._metadata),
            "created_at": self._created_at,
            "updated_at": self._updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Task:
        """Deserializes a Task instance from a dictionary."""
        if not isinstance(data, dict):
            raise TypeError("Task dictionary data must be a dict")

        return cls(
            task_id=data["task_id"],
            project_id=data["project_id"],
            title=data["title"],
            description=data.get("description", ""),
            status=TaskStatus.from_str(data.get("status", TaskStatus.PENDING)),
            priority=TaskPriority.from_str(data.get("priority", TaskPriority.NORMAL)),
            dependencies=set(data.get("dependencies", [])),
            component_id=data.get("component_id"),
            metadata=dict(data.get("metadata", {})),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )

    @classmethod
    def create(
        cls,
        project_id: str,
        title: str,
        description: str = "",
        priority: Union[str, TaskPriority] = TaskPriority.NORMAL,
        dependencies: Optional[Union[Set[str], List[str]]] = None,
        component_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> Task:
        """Factory method to create a new Task."""
        t_id = task_id or f"task_{uuid.uuid4().hex[:12]}"
        return cls(
            task_id=t_id,
            project_id=project_id,
            title=title,
            description=description,
            status=TaskStatus.PENDING,
            priority=priority,
            dependencies=dependencies,
            component_id=component_id,
            metadata=metadata,
        )
