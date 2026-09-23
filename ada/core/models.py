"""
ADA vNext â€” Core Domain Models
Provides streamlined, robust domain models for Project, Plan, Task, Event, Request, and Response.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union
import json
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


# ============================================================================
# ADA 0.5-G Durable Execution Trajectory & Recovery Domain Models
# ============================================================================


import hashlib
from ada.security.sanitizer import sanitize_output


def canonicalize_payload(payload: Any) -> bytes:
    """
    Produces a deterministic UTF-8 bytes representation for arbitrary JSON-serializable payloads.
    Guarantees:
    - Sorts keys recursively for dictionaries (sort_keys=True).
    - Compact separators (no extra whitespace).
    - Handles Enums, lists, dicts, sets deterministically.
    """
    def _normalize(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {str(k): _normalize(v) for k, v in sorted(obj.items(), key=lambda x: str(x[0]))}
        elif isinstance(obj, (list, tuple)):
            return [_normalize(item) for item in obj]
        elif isinstance(obj, (set, frozenset)):
            return sorted([_normalize(item) for item in obj], key=lambda x: str(x))
        elif isinstance(obj, Enum):
            return obj.value
        return obj

    normalized = _normalize(payload)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def compute_semantic_payload_hash(payload: Any) -> str:
    """
    Computes a deterministic SHA-256 hex digest of the canonicalized payload.
    """
    return hashlib.sha256(canonicalize_payload(payload)).hexdigest()


def build_idempotency_key(
    session_id: str,
    event_type: Union[str, 'TrajectoryEventType'],
    causal_root_id: str,
    payload: Any,
) -> str:
    """
    Deterministic helper for constructing session-scoped idempotency keys.
    Formula (0.5-G.1.2 Contract):
    SHA256( session_id || event_type || causal_root_id || semantic_payload_hash )
    """
    etype_str = event_type.value if isinstance(event_type, TrajectoryEventType) else str(event_type)
    payload_hash = compute_semantic_payload_hash(payload)

    raw_components = f"{session_id}\x1f{etype_str}\x1f{causal_root_id}\x1f{payload_hash}"
    return hashlib.sha256(raw_components.encode("utf-8")).hexdigest()


def prepare_observation_payload(
    stdout: Any,
    stderr: Any,
    exit_code: int = 0,
    max_len: int = 20000,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Prepares a safe observation payload for TrajectoryEvent (OBSERVATION_RECORDED).
    1. Runs fail-closed sanitize_output() on stdout and stderr.
    2. Computes SHA-256 hex digest on the FULL SANITIZED output before truncation.
    3. Truncates sanitized stdout/stderr to max_len (default 20,000 characters).
    """
    san_stdout, _ = sanitize_output(stdout)
    san_stderr, _ = sanitize_output(stderr)

    stdout_hash = hashlib.sha256(san_stdout.encode("utf-8")).hexdigest()
    stderr_hash = hashlib.sha256(san_stderr.encode("utf-8")).hexdigest()

    truncated_stdout = san_stdout[:max_len]
    truncated_stderr = san_stderr[:max_len]

    payload = {
        "exit_code": exit_code,
        "stdout_hash": stdout_hash,
        "stderr_hash": stderr_hash,
        "truncated_stdout": truncated_stdout,
        "truncated_stderr": truncated_stderr,
        "is_stdout_truncated": len(san_stdout) > max_len,
        "is_stderr_truncated": len(san_stderr) > max_len,
    }
    if extra:
        payload.update(extra)
    return payload


class CausalViolationError(ValueError):
    """
    Raised under fail-closed policy when an idempotency key is re-submitted
    with a conflicting semantic payload or event signature within the same session.
    """
    pass


class TrajectoryEventType(str, Enum):
    """Canonical event catalog for ADA 0.5-G Durable Execution Trajectory."""
    ACTION_PROPOSED = "ACTION_PROPOSED"
    ACTION_AUTHORIZED = "ACTION_AUTHORIZED"
    ACTION_REJECTED = "ACTION_REJECTED"

    EXECUTION_STARTED = "EXECUTION_STARTED"
    EXECUTION_COMPLETED = "EXECUTION_COMPLETED"

    OBSERVATION_RECORDED = "OBSERVATION_RECORDED"
    VERIFICATION_COMPLETED = "VERIFICATION_COMPLETED"

    STEP_COMPLETED = "STEP_COMPLETED"
    STEP_FAILED = "STEP_FAILED"

    ROLLBACK_STARTED = "ROLLBACK_STARTED"
    ROLLBACK_COMPLETED = "ROLLBACK_COMPLETED"

    REPLAN_STARTED = "REPLAN_STARTED"
    REPLAN_COMPLETED = "REPLAN_COMPLETED"

    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    RECONCILIATION_COMPLETED = "RECONCILIATION_COMPLETED"


class CertaintyState(str, Enum):
    """Physical state certainty classifications derived by Physical Reconciliation Engine."""
    KNOWN_NO_EFFECT = "KNOWN_NO_EFFECT"
    KNOWN_SUCCESS = "KNOWN_SUCCESS"
    KNOWN_FAILURE = "KNOWN_FAILURE"
    INFERRED_SUCCESS = "INFERRED_SUCCESS"
    INFERRED_FAILURE = "INFERRED_FAILURE"
    UNKNOWN_PHYSICAL_STATE = "UNKNOWN_PHYSICAL_STATE"
    CONFLICTING_PHYSICAL_STATE = "CONFLICTING_PHYSICAL_STATE"


class RecoveryAction(str, Enum):
    """Permitted operational recovery actions decided by Orchestrator / PolicyEngine."""
    CONTINUE = "CONTINUE"
    RETRY = "RETRY"
    ROLLBACK = "ROLLBACK"
    REPLAN = "REPLAN"
    RECONCILE = "RECONCILE"
    WAIT = "WAIT"
    HUMAN_INTERVENTION = "HUMAN_INTERVENTION"


@dataclass
class ReconciliationResult:
    """
    Output of PhysicalReconciliationEngine.
    Describes physical state certainty, evidence, and detected conflicts without ordering execution actions.
    """
    execution_id: str
    certainty: CertaintyState
    evidence_summary: Dict[str, Any] = field(default_factory=dict)
    detected_conflicts: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "certainty": self.certainty.value if isinstance(self.certainty, CertaintyState) else str(self.certainty),
            "evidence_summary": dict(self.evidence_summary),
            "detected_conflicts": list(self.detected_conflicts),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReconciliationResult":
        return cls(
            execution_id=data["execution_id"],
            certainty=CertaintyState(data["certainty"]),
            evidence_summary=dict(data.get("evidence_summary", {})),
            detected_conflicts=list(data.get("detected_conflicts", [])),
        )


@dataclass
class RecoveryDecision:
    """
    Decision object describing the chosen recovery action and rationale.
    Does NOT execute physical side-effects itself.
    """
    action: RecoveryAction
    rationale: str
    requires_reauthorization: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action.value if isinstance(self.action, RecoveryAction) else str(self.action),
            "rationale": self.rationale,
            "requires_reauthorization": self.requires_reauthorization,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RecoveryDecision":
        return cls(
            action=RecoveryAction(data["action"]),
            rationale=data.get("rationale", ""),
            requires_reauthorization=bool(data.get("requires_reauthorization", True)),
        )


@dataclass
class ExecutionAttempt:
    """
    Durable correlation entity representing an authorized execution attempt.
    INVARIANT: Cannot exist conceptually before an ApprovedExecutionRequest is issued by PolicyEngine.
    G.2 LIMITATION: ApprovedExecutionRequest referential persistence is deferred to the existing authorization/persistence layer.
    """
    execution_id: str
    session_id: str
    intent_id: str
    plan_id: str
    step_id: str
    action_id: str
    approved_request_id: str
    plan_revision: int = 1
    step_attempt: int = 1
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "PENDING"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.approved_request_id or not str(self.approved_request_id).strip():
            raise ValueError("ExecutionAttempt invariant violation: approved_request_id is required and cannot be empty.")
        if not self.execution_id or not str(self.execution_id).strip():
            raise ValueError("ExecutionAttempt invariant violation: execution_id is required.")
        if not self.session_id or not str(self.session_id).strip():
            raise ValueError("ExecutionAttempt invariant violation: session_id is required.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "intent_id": self.intent_id,
            "plan_id": self.plan_id,
            "plan_revision": self.plan_revision,
            "step_id": self.step_id,
            "step_attempt": self.step_attempt,
            "action_id": self.action_id,
            "approved_request_id": self.approved_request_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionAttempt":
        return cls(
            execution_id=data["execution_id"],
            session_id=data["session_id"],
            intent_id=data["intent_id"],
            plan_id=data["plan_id"],
            plan_revision=int(data.get("plan_revision", 1)),
            step_id=data["step_id"],
            step_attempt=int(data.get("step_attempt", 1)),
            action_id=data["action_id"],
            approved_request_id=data["approved_request_id"],
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
            status=data.get("status", "PENDING"),
            metadata=dict(data.get("metadata", {})),
        )


@dataclass
class TrajectoryEvent:
    """
    Immutable event in the execution trajectory stream.
    Acts as the single historical source of truth for session execution.
    """
    event_id: str
    session_id: str
    event_type: TrajectoryEventType
    sequence_number: int
    causal_root_id: str
    idempotency_key: str
    action_id: Optional[str] = None
    execution_id: Optional[str] = None
    causal_parent_id: Optional[str] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self) -> None:
        if isinstance(self.event_type, str) and not isinstance(self.event_type, TrajectoryEventType):
            object.__setattr__(self, "event_type", TrajectoryEventType(self.event_type))

        etype = self.event_type

        # Invariant checks per 0.5-G.1.2 contract:
        if etype in (TrajectoryEventType.ACTION_PROPOSED, TrajectoryEventType.ACTION_REJECTED):
            if not self.action_id or not str(self.action_id).strip():
                raise ValueError(f"TrajectoryEvent '{etype.value}' invariant violation: action_id is required.")
            if self.execution_id is not None:
                raise ValueError(f"TrajectoryEvent '{etype.value}' invariant violation: execution_id must be None for pre-execution events.")
            if etype == TrajectoryEventType.ACTION_PROPOSED:
                if self.causal_parent_id is not None:
                    raise ValueError("TrajectoryEvent 'ACTION_PROPOSED' invariant violation: causal_parent_id must be None (root event).")

        elif etype in (
            TrajectoryEventType.ACTION_AUTHORIZED,
            TrajectoryEventType.EXECUTION_STARTED,
            TrajectoryEventType.EXECUTION_COMPLETED,
            TrajectoryEventType.OBSERVATION_RECORDED,
            TrajectoryEventType.VERIFICATION_COMPLETED,
            TrajectoryEventType.STEP_COMPLETED,
            TrajectoryEventType.STEP_FAILED,
            TrajectoryEventType.ROLLBACK_STARTED,
            TrajectoryEventType.ROLLBACK_COMPLETED,
            TrajectoryEventType.RECONCILIATION_REQUIRED,
            TrajectoryEventType.RECONCILIATION_COMPLETED,
        ):
            if not self.action_id or not str(self.action_id).strip():
                raise ValueError(f"TrajectoryEvent '{etype.value}' invariant violation: action_id is required.")
            if not self.execution_id or not str(self.execution_id).strip():
                raise ValueError(f"TrajectoryEvent '{etype.value}' invariant violation: execution_id is required.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "session_id": self.session_id,
            "action_id": self.action_id,
            "execution_id": self.execution_id,
            "sequence_number": self.sequence_number,
            "causal_parent_id": self.causal_parent_id,
            "causal_root_id": self.causal_root_id,
            "event_type": self.event_type.value if isinstance(self.event_type, TrajectoryEventType) else str(self.event_type),
            "payload": dict(self.payload),
            "idempotency_key": self.idempotency_key,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TrajectoryEvent":
        return cls(
            event_id=data["event_id"],
            session_id=data["session_id"],
            action_id=data.get("action_id"),
            execution_id=data.get("execution_id"),
            sequence_number=int(data["sequence_number"]),
            causal_parent_id=data.get("causal_parent_id"),
            causal_root_id=data["causal_root_id"],
            event_type=TrajectoryEventType(data["event_type"]),
            payload=dict(data.get("payload", {})),
            idempotency_key=data["idempotency_key"],
            timestamp=data.get("timestamp", datetime.now(timezone.utc).isoformat()),
        )
