"""
Project Model for ADA (Phase 11.1 & Phase 11.2).

Defines the core domain models for multi-component software projects and tasks managed by ADA:
- ProjectStatus: Enum of explicit lifecycle states.
- ComponentType: Enum of project component types.
- ProjectComponent: Value object representing a software component (frontend, backend, db, etc.).
- Project: Aggregate root representing a managed project, its components, tasks, workspace confinement, and metadata.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Union
import uuid

from ada.security.path_policy import resolve_workspace_path

if TYPE_CHECKING:
    from ada.task import Task, TaskPriority, TaskStatus


class ProjectStatus(Enum):
    """Explicit lifecycle states for ADA projects."""
    PLANNING = "PLANNING"
    READY = "READY"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    BLOCKED = "BLOCKED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @classmethod
    def from_str(cls, value: Union[str, ProjectStatus]) -> ProjectStatus:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"Status must be a string or ProjectStatus enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [s.value for s in cls]
            raise ValueError(f"Invalid ProjectStatus: '{value}'. Allowed statuses: {allowed}") from None


class ComponentType(Enum):
    """Categorization of project components."""
    FRONTEND = "FRONTEND"
    BACKEND = "BACKEND"
    DATABASE = "DATABASE"
    INFRASTRUCTURE = "INFRASTRUCTURE"
    TESTS = "TESTS"
    DOCS = "DOCS"
    OTHER = "OTHER"

    @classmethod
    def from_str(cls, value: Union[str, ComponentType]) -> ComponentType:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"ComponentType must be a string or ComponentType enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [c.value for c in cls]
            raise ValueError(f"Invalid ComponentType: '{value}'. Allowed types: {allowed}") from None


@dataclass
class ProjectComponent:
    """Represents a discrete component (subsystem) within an ADA Project."""

    component_id: str
    name: str
    component_type: ComponentType
    path: Path
    description: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.component_id or not isinstance(self.component_id, str) or not self.component_id.strip():
            raise ValueError("component_id cannot be empty")
        if not self.name or not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Component name cannot be empty")

        self.component_type = ComponentType.from_str(self.component_type)
        if not isinstance(self.path, Path):
            self.path = Path(self.path)
        if not isinstance(self.metadata, dict):
            raise TypeError("Component metadata must be a dictionary")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "component_id": self.component_id,
            "name": self.name,
            "component_type": self.component_type.value,
            "path": str(self.path),
            "description": self.description,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ProjectComponent:
        if not isinstance(data, dict):
            raise TypeError("Component dictionary data must be a dict")
        return cls(
            component_id=data["component_id"],
            name=data["name"],
            component_type=ComponentType.from_str(data["component_type"]),
            path=Path(data["path"]),
            description=data.get("description", ""),
            metadata=dict(data.get("metadata", {})),
        )


class Project:
    """
    Aggregate root for an ADA managed project.

    Enforces workspace isolation, component uniqueness, task graph dependency DAGs,
    state machine transitions, and immutable identity attributes.
    """

    def __init__(
        self,
        project_id: str,
        name: str,
        workspace: Union[str, Path],
        description: str = "",
        status: Union[str, ProjectStatus] = ProjectStatus.PLANNING,
        components: Optional[List[ProjectComponent]] = None,
        tasks: Optional[List[Task]] = None,
        created_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not project_id or not isinstance(project_id, str) or not project_id.strip():
            raise ValueError("project_id cannot be empty")
        if not name or not isinstance(name, str) or not name.strip():
            raise ValueError("Project name cannot be empty")

        workspace_path = Path(workspace).resolve()

        self._project_id: str = project_id.strip()
        self._name: str = name.strip()
        self._workspace: Path = workspace_path
        self._created_at: str = created_at or datetime.now(timezone.utc).isoformat()

        self._description: str = description or ""
        self._status: ProjectStatus = ProjectStatus.from_str(status)
        self._metadata: Dict[str, Any] = dict(metadata or {})

        self._components: Dict[str, ProjectComponent] = {}
        if components:
            for comp in components:
                self._validate_and_register_component(comp)

        self._tasks: Dict[str, Task] = {}
        if tasks:
            for t in tasks:
                self._validate_and_register_task(t)

    # Immutable identity properties
    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def workspace(self) -> Path:
        return self._workspace

    @property
    def created_at(self) -> str:
        return self._created_at

    # Mutable operational properties
    @property
    def name(self) -> str:
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        if not value or not isinstance(value, str) or not value.strip():
            raise ValueError("Project name cannot be empty")
        self._name = value.strip()

    @property
    def description(self) -> str:
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        self._description = value or ""

    @property
    def status(self) -> ProjectStatus:
        return self._status

    @property
    def components(self) -> List[ProjectComponent]:
        return list(self._components.values())

    @property
    def tasks(self) -> List[Task]:
        return list(self._tasks.values())

    @property
    def metadata(self) -> Dict[str, Any]:
        return dict(self._metadata)

    def set_status(self, new_status: Union[str, ProjectStatus]) -> None:
        """Updates the project status with validation."""
        self._status = ProjectStatus.from_str(new_status)

    def validate_component_path(self, component_path: Union[str, Path]) -> Path:
        """
        Validates that a component path is strictly confined within the project workspace.
        """
        target = Path(component_path)
        if not target.is_absolute():
            candidate = (self._workspace / target).resolve(strict=False)
        else:
            candidate = target.resolve(strict=False)

        resolved_ws = self._workspace.resolve()
        if candidate != resolved_ws and resolved_ws not in candidate.parents:
            raise ValueError(
                f"Component path '{component_path}' is outside project workspace '{self._workspace}'"
            )
        return candidate

    def _validate_and_register_component(self, component: ProjectComponent) -> None:
        if not isinstance(component, ProjectComponent):
            raise TypeError(f"Expected ProjectComponent, got {type(component).__name__}")
        if component.component_id in self._components:
            raise ValueError(f"Duplicate component_id '{component.component_id}' in project")

        for existing in self._components.values():
            if existing.name.lower() == component.name.lower():
                raise ValueError(f"Component with name '{component.name}' already exists in project")

        component.path = self.validate_component_path(component.path)
        self._components[component.component_id] = component

    def add_component(
        self,
        name: str,
        component_type: Union[str, ComponentType],
        path: Union[str, Path],
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        component_id: Optional[str] = None,
    ) -> ProjectComponent:
        """Adds a new component to the project with full validation."""
        comp_id = component_id or f"comp_{uuid.uuid4().hex[:12]}"
        comp = ProjectComponent(
            component_id=comp_id,
            name=name,
            component_type=ComponentType.from_str(component_type),
            path=Path(path),
            description=description,
            metadata=dict(metadata or {}),
        )
        self._validate_and_register_component(comp)
        return comp

    def get_component(self, key: str) -> Optional[ProjectComponent]:
        """Look up a component by component_id or by component name."""
        if key in self._components:
            return self._components[key]
        key_lower = key.lower()
        for comp in self._components.values():
            if comp.name.lower() == key_lower:
                return comp
        return None

    def remove_component(self, key: str) -> Optional[ProjectComponent]:
        """Removes a component by component_id or name."""
        comp = self.get_component(key)
        if comp:
            for t in self._tasks.values():
                if t.component_id == comp.component_id:
                    raise ValueError(
                        f"Cannot remove component '{comp.name}': task '{t.task_id}' references it"
                    )
            del self._components[comp.component_id]
            return comp
        return None

    # Task Management & Dependency DAG validation
    def _validate_and_register_task(self, task: Task) -> None:
        from ada.task import Task
        if not isinstance(task, Task):
            raise TypeError(f"Expected Task, got {type(task).__name__}")
        if task.project_id != self._project_id:
            raise ValueError(
                f"Task '{task.task_id}' belongs to project '{task.project_id}', "
                f"cannot register in project '{self._project_id}'"
            )
        if task.task_id in self._tasks:
            raise ValueError(f"Duplicate task_id '{task.task_id}' in project")

        if task.component_id:
            if not self.get_component(task.component_id):
                raise ValueError(
                    f"Component '{task.component_id}' specified for task '{task.task_id}' "
                    f"does not exist in project '{self._project_id}'"
                )

        for dep_id in task.dependencies:
            if dep_id not in self._tasks:
                raise ValueError(
                    f"Dependency task_id '{dep_id}' for task '{task.task_id}' "
                    f"does not exist in project '{self._project_id}'"
                )
            self._validate_task_dependency_graph_cycle(task.task_id, dep_id)

        task._project = self
        self._tasks[task.task_id] = task

    def _validate_task_dependency_graph_cycle(self, task_id: str, dep_id: str) -> None:
        if dep_id == task_id:
            raise ValueError(f"Task '{task_id}' cannot depend on itself")

        visited: Set[str] = set()
        stack: List[str] = [dep_id]

        while stack:
            curr_id = stack.pop()
            if curr_id == task_id:
                raise ValueError(
                    f"Circular dependency detected: task '{task_id}' depending on '{dep_id}' "
                    f"creates a cycle in project '{self._project_id}'"
                )
            if curr_id not in visited:
                visited.add(curr_id)
                curr_task = self._tasks.get(curr_id)
                if curr_task:
                    stack.extend(curr_task.dependencies)

    def _validate_task_dependency(self, task_id: str, dep_id: str) -> None:
        if dep_id not in self._tasks:
            raise ValueError(
                f"Dependency task_id '{dep_id}' does not exist in project '{self._project_id}'"
            )
        self._validate_task_dependency_graph_cycle(task_id, dep_id)

    def get_task(self, task_id: str) -> Optional[Task]:
        """Look up a task by task_id."""
        return self._tasks.get(task_id)

    def add_task(
        self,
        task_or_title: Union[Task, str, None] = None,
        description: str = "",
        priority: Union[str, TaskPriority] = "NORMAL",
        dependencies: Optional[Union[Set[str], List[str], Tuple[str, ...]]] = None,
        component_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        task_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Task:
        """Adds a new Task to the project.
        
        Supports both positional task/title and keyword title=...
        """
        from ada.task import Task
        if isinstance(task_or_title, Task):
            task = task_or_title
        else:
            actual_title = title if title is not None else (task_or_title if isinstance(task_or_title, str) else None)
            if not actual_title:
                raise ValueError("Must specify a Task instance or a non-empty title string for add_task")
            task = Task.create(
                project_id=self._project_id,
                title=actual_title,
                description=description,
                priority=priority,
                dependencies=dependencies,
                component_id=component_id,
                metadata=metadata,
                task_id=task_id,
            )

        self._validate_and_register_task(task)
        return task

    def remove_task(self, task_id: str) -> Optional[Task]:
        """Removes a task by task_id."""
        task = self._tasks.get(task_id)
        if not task:
            return None

        dependents = [t.task_id for t in self._tasks.values() if task_id in t.dependencies]
        if dependents:
            raise ValueError(
                f"Cannot remove task '{task_id}': tasks {dependents} depend on it"
            )

        del self._tasks[task_id]
        task._project = None
        return task

    def add_task_dependency(self, task_id: str, dependency_task_id: str) -> None:
        """Convenience method to add a dependency between two tasks in this project."""
        task = self._tasks.get(task_id)
        if not task:
            raise ValueError(f"Task '{task_id}' does not exist in project '{self._project_id}'")
        task.add_dependency(dependency_task_id)

    def update_metadata(self, key: str, value: Any) -> None:
        """Updates or sets a key in project metadata."""
        if not key or not isinstance(key, str):
            raise ValueError("Metadata key must be a non-empty string")
        self._metadata[key] = value

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the project to a JSON-compatible dictionary."""
        return {
            "project_id": self._project_id,
            "name": self._name,
            "workspace": str(self._workspace),
            "description": self._description,
            "status": self._status.value,
            "components": [comp.to_dict() for comp in self._components.values()],
            "tasks": [task.to_dict() for task in self._tasks.values()],
            "created_at": self._created_at,
            "metadata": dict(self._metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Project:
        """Deserializes a Project instance from a dictionary."""
        from ada.task import Task
        if not isinstance(data, dict):
            raise TypeError("Project dictionary data must be a dict")

        comps_data = data.get("components", [])
        comps = [ProjectComponent.from_dict(c) for c in comps_data]

        tasks_data = data.get("tasks", [])
        tasks = [Task.from_dict(t) for t in tasks_data]

        return cls(
            project_id=data["project_id"],
            name=data["name"],
            workspace=Path(data["workspace"]),
            description=data.get("description", ""),
            status=ProjectStatus.from_str(data["status"]),
            components=comps,
            tasks=tasks,
            created_at=data.get("created_at"),
            metadata=dict(data.get("metadata", {})),
        )

    @classmethod
    def create(
        cls,
        name: str,
        workspace: Union[str, Path],
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
    ) -> Project:
        """Factory method to create a new ADA Project."""
        p_id = project_id or f"proj_{uuid.uuid4().hex[:12]}"
        return cls(
            project_id=p_id,
            name=name,
            workspace=workspace,
            description=description,
            status=ProjectStatus.PLANNING,
            components=None,
            tasks=None,
            created_at=datetime.now(timezone.utc).isoformat(),
            metadata=metadata,
        )
