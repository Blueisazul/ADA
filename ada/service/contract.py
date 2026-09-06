from __future__ import annotations
import time
import time
"""
Service Contract Models for ADA Framework.
Defines Request, Response, Status, and Contract Version.
"""


from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
import uuid

CONTRACT_VERSION: str = "0.1"


class ServiceStatus(str, Enum):
    """
    Lifecycle status of a client ServiceRequest.
    Independent from internal TaskStatus and ProjectStatus.
    """
    ACCEPTED = "ACCEPTED"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"

    @classmethod
    def from_str(cls, value: str) -> ServiceStatus:
        """Parses a string into a ServiceStatus enum value."""
        try:
            return cls(value.upper())
        except ValueError:
            raise ValueError(f"Unknown ServiceStatus value: '{value}'")


@dataclass(frozen=True)
class ServiceRequest:
    """
    Immutable and serializable request to ADAService.
    Does NOT contain execution logic.
    """
    objective: str
    workspace: str
    request_id: str = field(default_factory=lambda: f"req_{uuid.uuid4().hex[:12]}")
    project_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    options: Dict[str, Any] = field(default_factory=dict)
    owner_principal_id: Optional[str] = None
    created_at: str = field(default_factory=lambda: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))

    def __post_init__(self) -> None:
        """Validates ServiceRequest attributes."""
        if not self.request_id or not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("request_id must be a non-empty string")

        if not self.objective or not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("objective must be a non-empty string")

        if not self.workspace or not isinstance(self.workspace, (str, Path)):
            raise ValueError("workspace must be a valid path string or Path object")

        ws_str = str(self.workspace).strip()
        if not ws_str:
            raise ValueError("workspace path cannot be empty")

        ws_path = Path(ws_str)
        if not ws_path.is_absolute():
            raise ValueError(f"workspace path must be absolute, got: '{ws_str}'")

        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be a dictionary")

        if not isinstance(self.options, dict):
            raise ValueError("options must be a dictionary")

    @classmethod
    def create(
        cls,
        objective: str,
        workspace: Union[str, Path],
        request_id: Optional[str] = None,
        project_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        options: Optional[Dict[str, Any]] = None,
        owner_principal_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> ServiceRequest:
        """Factory method to create a validated ServiceRequest."""
        req_id = request_id.strip() if request_id and request_id.strip() else f"req_{uuid.uuid4().hex[:12]}"
        if not workspace or not str(workspace).strip():
            raise ValueError("workspace path cannot be empty")
        ws_p = Path(workspace)
        if not ws_p.is_absolute():
            raise ValueError(f"workspace path must be absolute, got: '{workspace}'")
        ws_norm = str(ws_p.resolve())
        return cls(
            request_id=req_id,
            objective=objective.strip() if objective else "",
            workspace=ws_norm,
            project_id=project_id,
            metadata=dict(metadata or {}),
            options=dict(options or {}), owner_principal_id=owner_principal_id,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serializes ServiceRequest to a dictionary."""
        return {
            "contract_version": CONTRACT_VERSION,
            "request_id": self.request_id,
            "objective": self.objective,
            "workspace": str(self.workspace),
            "project_id": self.project_id,
            "metadata": dict(self.metadata),
            "options": dict(self.options),
            "owner_principal_id": self.owner_principal_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ServiceRequest:
        """Deserializes ServiceRequest from a dictionary."""
        return cls.create(
            request_id=data.get("request_id"),
            objective=data.get("objective", ""),
            workspace=data.get("workspace", ""),
            project_id=data.get("project_id"),
            metadata=data.get("metadata"),
            options=data.get("options"),
        )


@dataclass(frozen=True)
class ServiceResponse:
    """
    Structured response returned by ADAService upon completion/failure.
    Summarizes execution, plan, and verification results.
    """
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
        """Serializes ServiceResponse to a dictionary."""
        return {
            "contract_version": CONTRACT_VERSION,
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

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ServiceResponse:
        """Deserializes ServiceResponse from a dictionary."""
        return cls(
            request_id=data["request_id"],
            project_id=data.get("project_id", ""),
            status=ServiceStatus.from_str(data["status"]),
            success=data["success"],
            objective=data.get("objective", ""),
            summary=data.get("summary", ""),
            plan_id=data.get("plan_id"),
            task_results=dict(data.get("task_results", {})),
            verification_results=dict(data.get("verification_results", {})),
            errors=list(data.get("errors", [])),
            metadata=dict(data.get("metadata", {})),
            started_at=data.get("started_at", ""),
            finished_at=data.get("finished_at", ""),
            duration_ms=data.get("duration_ms", 0),
        )


