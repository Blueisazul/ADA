"""
ADA vNext â€” Core Domain Models
Provides streamlined, robust domain models for Project, Plan, Task, Event, Request, and Response.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union
import uuid

from ada.domain.task import Task, TaskPriority, TaskStatus

from ada.domain.project import (
    Project,
    ProjectComponent,
    ProjectStatus,
    ComponentType,
)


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


class AgentLoopState(str, Enum):
    """Explicit lifecycle states for AgentLoop."""
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    OBSERVING = "OBSERVING"
    DIAGNOSING = "DIAGNOSING"
    MODIFYING = "MODIFYING"
    TESTING = "TESTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    ITERATION_LIMIT = "ITERATION_LIMIT"


class AgentDecisionType(str, Enum):
    """Structured decision types produced by AgentReasoner."""
    CONTINUE = "CONTINUE"
    MODIFY = "MODIFY"
    RETRY = "RETRY"
    COMPLETE = "COMPLETE"
    FAIL = "FAIL"
    TOOL_CALL = "TOOL_CALL"


@dataclass(frozen=True)
class FileModificationRequest:
    """Governed file modification request."""
    path: Path
    replacement_content: str
    reason: str
    target_content: Optional[str] = None


@dataclass(frozen=True)
class AgentDecision:
    """Structured decision output from reasoner."""
    decision_type: AgentDecisionType
    reason: str
    modification_request: Optional[FileModificationRequest] = None
    next_command: Optional[List[str]] = None
    tool_request: Optional[Any] = None


@dataclass
class AgentIteration:
    """Full telemetry capture for a single loop iteration."""
    iteration_id: str
    attempt_number: int
    state: AgentLoopState
    input_objective: str
    action_command: Tuple[str, ...]
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    diagnosis: str = ""
    decision: Optional[AgentDecision] = None
    execution_success: bool = False
    verification_success: bool = False
    error: Optional[str] = None
