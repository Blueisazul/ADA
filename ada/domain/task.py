"""
Canonical Task Domain Model for ADA 0.4.
Combines strict state transition rules, priority levels, DAG dependency handling,
and properties required by domain, planner, and orchestrator components.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple, Union
import uuid

if TYPE_CHECKING:
    from ada.domain.project import Project
    from ada.planning.models import PlanStep


class TaskStatus(str, Enum):
    """Explicit lifecycle states and transition rules for ADA tasks."""
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    BLOCKED = "BLOCKED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    SKIPPED = "SKIPPED"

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


# Allowed state transitions: Source -> Allowed Target States
# Preserved strictly in 8.5-A: transition behavior changes are deferred to subsequent execution phases.
_VALID_TRANSITIONS: Dict[TaskStatus, Set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.BLOCKED},
    TaskStatus.READY: {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.BLOCKED},
    TaskStatus.RUNNING: {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED},
    TaskStatus.BLOCKED: {TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.CANCELLED},
    TaskStatus.FAILED: {TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.CANCELLED},
    TaskStatus.COMPLETED: set(),
    TaskStatus.CANCELLED: set(),
    TaskStatus.WAITING_FOR_APPROVAL: set(),
    TaskStatus.SKIPPED: set(),
}


class TaskPriority(str, Enum):
    """Priority levels for ADA tasks."""
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    NORMAL = "NORMAL"
    LOW = "LOW"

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
    Canonical Aggregate Domain Entity representing an actionable unit of work.
    Completely decoupled from LLM providers, CLI, SQLite, or execution runtimes.
    """

    def __init__(
        self,
        task_id: Optional[str] = None,
        project_id: str = "default_project",
        title: Optional[str] = None,
        description: str = "",
        status: Union[str, TaskStatus] = TaskStatus.PENDING,
        priority: Union[str, TaskPriority] = TaskPriority.NORMAL,
        parent_id: Optional[str] = None,
        dependencies: Optional[Union[Set[str], List[str], Tuple[str, ...]]] = None,
        allowed_tools: Optional[List[str]] = None,
        affected_paths: Optional[List[str]] = None,
        verification_criteria: Optional[List[str]] = None,
        component_id: Optional[str] = None,
        attempts: int = 0,
        last_error: Optional[str] = None,
        result_summary: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
        # Keyword aliases for backward compatibility
        id: Optional[str] = None,
        objective: Optional[str] = None,
        result: Optional[str] = None,
    ) -> None:
        actual_id = id or task_id
        if not actual_id or not isinstance(actual_id, str) or not actual_id.strip():
            raise ValueError("task_id cannot be empty")
        if not project_id or not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id cannot be empty")
        
        actual_title = title or objective
        if not actual_title or not isinstance(actual_title, str) or not actual_title.strip():
            raise ValueError("Task title/objective cannot be empty")

        now_iso = datetime.now(timezone.utc).isoformat()

        self._task_id: str = actual_id.strip()
        self._project_id: str = project_id.strip()
        self._created_at: str = created_at or now_iso

        self._objective: str = actual_title.strip()
        self._description: str = description or ""
        self._status: TaskStatus = TaskStatus.from_str(status)
        self._priority: TaskPriority = TaskPriority.from_str(priority)
        self._parent_id: Optional[str] = parent_id.strip() if parent_id else None
        self._component_id: Optional[str] = component_id.strip() if component_id else None
        
        self._allowed_tools: List[str] = list(allowed_tools or [])
        self._affected_paths: List[str] = list(affected_paths or [])
        self._verification_criteria: List[str] = list(verification_criteria or [])
        self._attempts: int = int(attempts)
        self._last_error: Optional[str] = last_error
        self._result_summary: Optional[str] = result_summary or result

        self._metadata: Dict[str, Any] = dict(metadata or {})
        self._updated_at: str = updated_at or self._created_at

        self._dependencies: Set[str] = set()
        self._project: Optional[Project] = None
        if dependencies:
            for dep in dependencies:
                self.add_dependency(dep, _touch=False)

    # --- Immutable Identity Properties ---
    @property
    def id(self) -> str:
        return self._task_id

    @property
    def task_id(self) -> str:
        return self._task_id

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def created_at(self) -> str:
        return self._created_at

    # --- Operational Properties ---
    @property
    def title(self) -> str:
        return self._objective

    @title.setter
    def title(self, value: str) -> None:
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("Task title cannot be empty")
        self._objective = value.strip()
        self._touch()

    @property
    def objective(self) -> str:
        return self._objective

    @objective.setter
    def objective(self, value: str) -> None:
        self.title = value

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
    def parent_id(self) -> Optional[str]:
        return self._parent_id

    @parent_id.setter
    def parent_id(self, value: Optional[str]) -> None:
        self._parent_id = value.strip() if value else None
        self._touch()

    @property
    def dependencies(self) -> Tuple[str, ...]:
        return tuple(sorted(self._dependencies))

    @property
    def allowed_tools(self) -> List[str]:
        return list(self._allowed_tools)

    @allowed_tools.setter
    def allowed_tools(self, value: List[str]) -> None:
        self._allowed_tools = list(value or [])
        self._touch()

    @property
    def affected_paths(self) -> List[str]:
        return list(self._affected_paths)

    @affected_paths.setter
    def affected_paths(self, value: List[str]) -> None:
        self._affected_paths = list(value or [])
        self._touch()

    @property
    def verification_criteria(self) -> List[str]:
        return list(self._verification_criteria)

    @verification_criteria.setter
    def verification_criteria(self, value: List[str]) -> None:
        self._verification_criteria = list(value or [])
        self._touch()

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
    def attempts(self) -> int:
        return self._attempts

    @attempts.setter
    def attempts(self, value: int) -> None:
        self._attempts = max(0, int(value))
        self._touch()

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @last_error.setter
    def last_error(self, value: Optional[str]) -> None:
        self._last_error = value
        self._touch()

    @property
    def result_summary(self) -> Optional[str]:
        return self._result_summary

    @result_summary.setter
    def result_summary(self, value: Optional[str]) -> None:
        self._result_summary = value
        self._touch()

    @property
    def result(self) -> Optional[str]:
        return self._result_summary

    @result.setter
    def result(self, value: Optional[str]) -> None:
        self.result_summary = value

    @property
    def metadata(self) -> Dict[str, Any]:
        return dict(self._metadata)

    @property
    def updated_at(self) -> str:
        return self._updated_at

    def _touch(self) -> None:
        self._updated_at = datetime.now(timezone.utc).isoformat()

    def set_status(self, target_status: Union[str, TaskStatus]) -> None:
        """Updates task status enforcing strict valid transition rules."""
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
        """Adds a dependency task_id to this task."""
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
            "id": self._task_id,
            "task_id": self._task_id,
            "project_id": self._project_id,
            "title": self._objective,
            "objective": self._objective,
            "description": self._description,
            "status": self._status.value,
            "priority": self._priority.value,
            "parent_id": self._parent_id,
            "dependencies": sorted(list(self._dependencies)),
            "allowed_tools": list(self._allowed_tools),
            "affected_paths": list(self._affected_paths),
            "verification_criteria": list(self._verification_criteria),
            "component_id": self._component_id,
            "attempts": self._attempts,
            "last_error": self._last_error,
            "result_summary": self._result_summary,
            "result": self._result_summary,
            "metadata": dict(self._metadata),
            "created_at": self._created_at,
            "updated_at": self._updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Task:
        """Deserializes a Task instance from a dictionary."""
        if not isinstance(data, dict):
            raise TypeError("Task dictionary data must be a dict")

        task_id = data.get("task_id") or data.get("id")
        title = data.get("title") or data.get("objective")
        status_val = data.get("status", TaskStatus.PENDING)

        return cls(
            task_id=task_id,
            project_id=data.get("project_id", "default_project"),
            title=title,
            description=data.get("description", ""),
            status=TaskStatus.from_str(status_val),
            priority=TaskPriority.from_str(data.get("priority", TaskPriority.NORMAL)),
            parent_id=data.get("parent_id"),
            dependencies=set(data.get("dependencies", [])),
            allowed_tools=list(data.get("allowed_tools", [])),
            affected_paths=list(data.get("affected_paths", [])),
            verification_criteria=list(data.get("verification_criteria", [])),
            component_id=data.get("component_id"),
            attempts=int(data.get("attempts", 0)),
            last_error=data.get("last_error"),
            result_summary=data.get("result_summary") or data.get("result"),
            metadata=dict(data.get("metadata", {})),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )

    @classmethod
    def create(
        cls,
        project_id: str = "default_project",
        title: Optional[str] = None,
        description: str = "",
        priority: Union[str, TaskPriority] = TaskPriority.NORMAL,
        dependencies: Optional[Union[Set[str], List[str]]] = None,
        component_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
        # Alternative positional/keyword aliases
        id: Optional[str] = None,
        objective: Optional[str] = None,
    ) -> Task:
        """Factory method to create a new Task."""
        t_id = id or task_id or f"task_{uuid.uuid4().hex[:12]}"
        return cls(
            task_id=t_id,
            project_id=project_id,
            title=title or objective,
            description=description,
            status=TaskStatus.PENDING,
            priority=priority,
            dependencies=dependencies,
            component_id=component_id,
            metadata=metadata,
        )

    @classmethod
    def from_plan_step(cls, step: "PlanStep", project_id: str = "default_project") -> Task:
        """Adapter method creating a domain Task from a PlanStep DTO."""
        raw_status = step.status if isinstance(step.status, str) else step.status.value
        # Defensive compatibility mapping: PlanStepState.VERIFYING represents active verification
        # in orchestrator execution. As TaskStatus does not define a separate VERIFYING state,
        # it maps defensively to TaskStatus.RUNNING for domain compatibility (NOT conceptual equivalence).
        if raw_status == "VERIFYING":
            task_status = TaskStatus.RUNNING
        else:
            task_status = TaskStatus.from_str(raw_status)

        return cls(
            task_id=step.id,
            project_id=project_id,
            title=step.objective,
            status=task_status,
            dependencies=list(step.dependencies),
            allowed_tools=list(step.allowed_tools),
            affected_paths=list(step.affected_paths),
            verification_criteria=list(step.verification_criteria),
            attempts=step.attempts,
            last_error=step.last_error,
            result_summary=step.result,
        )
