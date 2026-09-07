"""
ADA vNext â€” Core Domain Models
Provides streamlined, robust domain models for Project, Plan, Task, Event, Request, and Response.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union
import uuid

class TaskStatus(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"

    @classmethod
    def from_str(cls, val: Union[str, "TaskStatus"]) -> "TaskStatus":
        if isinstance(val, cls):
            return val
        if not isinstance(val, str):
            raise TypeError(f"TaskStatus must be string or TaskStatus enum, got {type(val).__name__}")
        cleaned = val.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            raise ValueError(f"Invalid TaskStatus: '{val}'") from None

class TaskPriority(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    NORMAL = "NORMAL"
    LOW = "LOW"

    @classmethod
    def from_str(cls, val: Union[str, "TaskPriority"]) -> "TaskPriority":
        if isinstance(val, cls):
            return val
        if not isinstance(val, str):
            raise TypeError(f"TaskPriority must be string or TaskPriority enum, got {type(val).__name__}")
        cleaned = val.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            raise ValueError(f"Invalid TaskPriority: '{val}'") from None

@dataclass
class Task:
    task_id: str
    project_id: str
    title: str
    description: str = ""
    status: TaskStatus = TaskStatus.PENDING
    priority: TaskPriority = TaskPriority.NORMAL
    dependencies: List[str] = field(default_factory=list)
    component_id: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)

    def set_status(self, new_status: TaskStatus) -> None:
        self.status = TaskStatus.from_str(new_status)
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def add_dependency(self, dep_task_id: str) -> None:
        if dep_task_id == self.task_id:
            raise ValueError(f"Task '{self.task_id}' cannot depend on itself")
        if dep_task_id not in self.dependencies:
            self.dependencies.append(dep_task_id)
            self.updated_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "project_id": self.project_id,
            "title": self.title,
            "description": self.description,
            "status": self.status.value,
            "priority": self.priority.value,
            "dependencies": list(self.dependencies),
            "component_id": self.component_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Task":
        return cls(
            task_id=data["task_id"],
            project_id=data["project_id"],
            title=data["title"],
            description=data.get("description", ""),
            status=TaskStatus.from_str(data["status"]),
            priority=TaskPriority.from_str(data["priority"]),
            dependencies=list(data.get("dependencies", [])),
            component_id=data.get("component_id"),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
            metadata=dict(data.get("metadata", {})),
        )

@dataclass
class ProjectComponent:
    component_id: str
    project_id: str
    name: str
    component_type: str
    path: str
    description: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "component_id": self.component_id,
            "project_id": self.project_id,
            "name": self.name,
            "component_type": self.component_type,
            "path": self.path,
            "description": self.description,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProjectComponent":
        return cls(
            component_id=data["component_id"],
            project_id=data["project_id"],
            name=data["name"],
            component_type=data["component_type"],
            path=data["path"],
            description=data.get("description", ""),
            metadata=dict(data.get("metadata", {})),
        )

class ProjectStatus(str, Enum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

class Project:
    def __init__(
        self,
        name: str,
        workspace: Union[str, Path],
        project_id: Optional[str] = None,
        description: str = "",
        status: ProjectStatus = ProjectStatus.ACTIVE,
        created_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not name or not isinstance(name, str) or not name.strip():
            raise ValueError("Project name must be a non-empty string")
        self.project_id = project_id or f"proj_{uuid.uuid4().hex[:12]}"
        self.name = name.strip()
        self.workspace = str(Path(workspace).resolve())
        self.description = description
        self.status = ProjectStatus(status) if isinstance(status, str) else status
        self.created_at = created_at or datetime.now(timezone.utc).isoformat()
        self.metadata = dict(metadata or {})
        self._tasks: Dict[str, Task] = {}
        self._components: Dict[str, ProjectComponent] = {}

    @property
    def tasks(self) -> List[Task]:
        return list(self._tasks.values())

    @property
    def components(self) -> List[ProjectComponent]:
        return list(self._components.values())

    def add_task(
        self,
        title: str,
        description: str = "",
        priority: Union[str, TaskPriority] = TaskPriority.NORMAL,
        component_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> Task:
        t_id = task_id or f"task_{uuid.uuid4().hex[:12]}"
        task = Task(
            task_id=t_id,
            project_id=self.project_id,
            title=title,
            description=description,
            priority=TaskPriority.from_str(priority),
            component_id=component_id,
        )
        self._tasks[t_id] = task
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        return self._tasks.get(task_id)

    def add_task_dependency(self, task_id: str, depends_on_id: str) -> None:
        if task_id not in self._tasks:
            raise KeyError(f"Task '{task_id}' not found in project")
        if depends_on_id not in self._tasks:
            raise KeyError(f"Dependency task '{depends_on_id}' not found in project")
        self._tasks[task_id].add_dependency(depends_on_id)
        self._detect_cycles()

    def add_component(self, name: str, component_type: str, path: str, description: str = "") -> ProjectComponent:
        c_id = f"comp_{uuid.uuid4().hex[:8]}"
        comp = ProjectComponent(
            component_id=c_id,
            project_id=self.project_id,
            name=name,
            component_type=component_type,
            path=path,
            description=description,
        )
        self._components[c_id] = comp
        return comp

    def _detect_cycles(self) -> None:
        visited: Set[str] = set()
        rec_stack: Set[str] = set()

        def dfs(node: str) -> None:
            visited.add(node)
            rec_stack.add(node)
            task = self._tasks.get(node)
            if task:
                for dep in task.dependencies:
                    if dep not in visited:
                        dfs(dep)
                    elif dep in rec_stack:
                        raise ValueError(f"Dependency cycle detected involving task '{dep}'")
            rec_stack.remove(node)

        for tid in self._tasks:
            if tid not in visited:
                dfs(tid)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project_id": self.project_id,
            "name": self.name,
            "workspace": self.workspace,
            "description": self.description,
            "status": self.status.value,
            "created_at": self.created_at,
            "metadata": self.metadata,
            "tasks": [t.to_dict() for t in self._tasks.values()],
            "components": [c.to_dict() for c in self._components.values()],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Project":
        proj = cls(
            name=data["name"],
            workspace=data["workspace"],
            project_id=data["project_id"],
            description=data.get("description", ""),
            status=ProjectStatus(data.get("status", "ACTIVE")),
            created_at=data.get("created_at"),
            metadata=dict(data.get("metadata", {})),
        )
        for cd in data.get("components", []):
            c = ProjectComponent.from_dict(cd)
            proj._components[c.component_id] = c
        for td in data.get("tasks", []):
            t = Task.from_dict(td)
            proj._tasks[t.task_id] = t
        return proj

class PlanStatus(str, Enum):
    DRAFT = "DRAFT"
    READY = "READY"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

@dataclass
class Plan:
    plan_id: str
    project_id: str
    objective: str
    task_ids: List[str] = field(default_factory=list)
    status: PlanStatus = PlanStatus.READY
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, project_id: str, objective: str, task_ids: Optional[List[str]] = None, plan_id: Optional[str] = None) -> 'Plan':
        pid = plan_id or f'plan_{uuid.uuid4().hex[:8]}'
        return cls(plan_id=pid, project_id=project_id, objective=objective, task_ids=list(task_ids or []))

    def validate(self, project: Project) -> None:
        if self.project_id != project.project_id:
            raise ValueError(f"Plan project_id '{self.project_id}' does not match Project '{project.project_id}'")
        for tid in self.task_ids:
            if not project.get_task(tid):
                raise ValueError(f"Task '{tid}' referenced in plan not found in project")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "project_id": self.project_id,
            "objective": self.objective,
            "task_ids": list(self.task_ids),
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Plan":
        return cls(
            plan_id=data["plan_id"],
            project_id=data["project_id"],
            objective=data["objective"],
            task_ids=list(data.get("task_ids", [])),
            status=PlanStatus(data.get("status", "READY")),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
            metadata=dict(data.get("metadata", {})),
        )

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
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "payload": dict(self.payload),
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
            timestamp=datetime.now(timezone.utc).isoformat(),
            project_id=project_id,
            task_id=task_id,
            payload=payload or {},
        )

class ServiceStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"

@dataclass
class ServiceRequest:
    request_id: str
    objective: str
    workspace: str
    owner_principal_id: Optional[str] = None
    project_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    options: Dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @classmethod
    def create(
        cls,
        objective: str,
        workspace: Union[str, Path],
        request_id: Optional[str] = None,
        owner_principal_id: Optional[str] = None,
        project_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> "ServiceRequest":
        if not objective or not isinstance(objective, str) or not objective.strip():
            raise ValueError("Objective must be a non-empty string")
        if not workspace:
            raise ValueError("Workspace must be provided")
        return cls(
            request_id=request_id or f"req_{uuid.uuid4().hex[:12]}",
            objective=objective.strip(),
            workspace=str(Path(workspace).resolve()),
            owner_principal_id=owner_principal_id,
            project_id=project_id,
            metadata=dict(metadata or {}),
            options=dict(options or {}),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "objective": self.objective,
            "workspace": self.workspace,
            "owner_principal_id": self.owner_principal_id,
            "project_id": self.project_id,
            "metadata": dict(self.metadata),
            "options": dict(self.options),
            "created_at": self.created_at,
        }

@dataclass
class ServiceResponse:
    request_id: str
    project_id: str
    status: ServiceStatus
    success: bool
    objective: str
    summary: str
    plan_id: Optional[str] = None
    task_results: Dict[str, Any] = field(default_factory=dict)
    verification_results: Dict[str, Any] = field(default_factory=dict)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "project_id": self.project_id,
            "status": self.status.value,
            "success": self.success,
            "objective": self.objective,
            "summary": self.summary,
            "plan_id": self.plan_id,
            "task_results": dict(self.task_results),
            "verification_results": dict(self.verification_results),
            "errors": list(self.errors),
            "metadata": dict(self.metadata),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
        }

