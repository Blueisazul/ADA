# type: ignore
"""
Canonical Planning Models for ADA 0.4 / 0.5 Domain Layer.
Provides dataclasses and enums for structured, DAG-based executable plans.
Agnostic of LLMs, filesystem I/O, network, or persistence runtimes.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional
import uuid

from ada.domain.goal import Goal
from ada.domain.intent import ExecutionIntent


class PlanState(str, Enum):
    """Lifecycle states for a StructuredPlan."""
    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RUNNING = "RUNNING"
    REPLANNING = "REPLANNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"


class PlanStepState(str, Enum):
    """Lifecycle states for individual PlanStep nodes."""
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    VERIFYING = "VERIFYING"


@dataclass
class PlanStep:
    """Individual step node within a StructuredPlan."""
    id: str
    objective: str
    dependencies: List[str] = field(default_factory=list)
    status: PlanStepState = PlanStepState.PENDING
    allowed_tools: List[str] = field(default_factory=list)
    affected_paths: List[str] = field(default_factory=list)
    verification_criteria: List[str] = field(default_factory=list)
    criterion_ids: List[str] = field(default_factory=list)
    attempts: int = 0
    last_error: Optional[str] = None
    result: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serializes step to a JSON-safe dictionary."""
        return {
            "id": self.id,
            "objective": self.objective,
            "dependencies": list(self.dependencies),
            "status": self.status.value if isinstance(self.status, Enum) else str(self.status),
            "allowed_tools": list(self.allowed_tools),
            "affected_paths": list(self.affected_paths),
            "verification_criteria": list(self.verification_criteria),
            "criterion_ids": list(self.criterion_ids),
            "attempts": self.attempts,
            "last_error": self.last_error,
            "result": self.result,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PlanStep":
        """Deserializes step from a dictionary."""
        status_val = data.get("status", PlanStepState.PENDING.value)
        try:
            status = PlanStepState(status_val)
        except ValueError:
            status = PlanStepState.PENDING

        return cls(
            id=str(data["id"]).strip(),
            objective=str(data.get("objective", "")).strip(),
            dependencies=[str(d).strip() for d in data.get("dependencies", [])],
            status=status,
            allowed_tools=[str(t).strip() for t in data.get("allowed_tools", [])],
            affected_paths=[str(p).strip() for p in data.get("affected_paths", [])],
            verification_criteria=[str(c).strip() for c in data.get("verification_criteria", [])],
            criterion_ids=[str(cid).strip() for cid in data.get("criterion_ids", []) if str(cid).strip()],
            attempts=int(data.get("attempts", 0)),
            last_error=data.get("last_error"),
            result=data.get("result"),
        )

    def to_task(self, project_id: str = "default_project") -> Any:
        """Adapter method converting PlanStep DTO into a canonical domain Task."""
        from ada.domain.task import Task
        return Task.from_plan_step(self, project_id=project_id)


@dataclass
class PlanRevision:
    """Historical audit record of a plan revision / replan."""
    revision: int
    reason: str
    previous_plan_summary: Dict[str, Any]
    triggering_evidence: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "revision": self.revision,
            "reason": self.reason,
            "previous_plan_summary": dict(self.previous_plan_summary),
            "triggering_evidence": self.triggering_evidence,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PlanRevision":
        return cls(
            revision=int(data.get("revision", 0)),
            reason=str(data.get("reason", "")),
            previous_plan_summary=dict(data.get("previous_plan_summary", {})),
            triggering_evidence=str(data.get("triggering_evidence", "")),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
        )


@dataclass
class StructuredPlan:
    """Complete decomposed plan aggregate for a task."""
    plan_id: str
    goal: str
    intent_id: str = ""
    steps: List[PlanStep] = field(default_factory=list)
    state: PlanState = PlanState.DRAFT
    revision: int = 0
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    revisions: List[PlanRevision] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    execution_intent: Optional[ExecutionIntent] = None

    @classmethod
    def create(
        cls,
        goal: str,
        steps: List[PlanStep],
        plan_id: Optional[str] = None,
        intent_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        execution_intent: Optional[ExecutionIntent] = None,
    ) -> "StructuredPlan":
        pid = plan_id or f"plan_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc).isoformat()
        intent = execution_intent
        if intent is None and metadata and "execution_intent" in metadata:
            raw = metadata["execution_intent"]
            if isinstance(raw, ExecutionIntent):
                intent = raw
            elif isinstance(raw, dict):
                intent = ExecutionIntent.from_dict(raw)
        resolved_intent_id = intent_id or (intent.intent_id if intent else "")
        return cls(
            plan_id=pid,
            goal=goal,
            intent_id=resolved_intent_id,
            steps=steps,
            state=PlanState.DRAFT,
            revision=0,
            created_at=now,
            updated_at=now,
            metadata=metadata or {},
            execution_intent=intent,
        )

    def get_step(self, step_id: str) -> Optional[PlanStep]:
        """Returns step by ID if present."""
        clean_id = str(step_id).strip()
        for step in self.steps:
            if step.id == clean_id:
                return step
        return None

    @property
    def affected_paths(self) -> List[str]:
        """Returns the unique sorted list of all affected paths across all steps."""
        paths: List[str] = []
        for step in self.steps:
            for p in getattr(step, "affected_paths", []):
                p_str = str(p).strip()
                if p_str and p_str not in paths:
                    paths.append(p_str)
        return sorted(paths)

    @property
    def goal_domain(self) -> Optional[Goal]:
        """
        Reconstructs the canonical Goal domain object from metadata if present.
        """
        if "goal_domain" in self.metadata and isinstance(self.metadata["goal_domain"], dict):
            return Goal.from_dict(self.metadata["goal_domain"])
        return None

    @property
    def goal_hash(self) -> Optional[str]:
        """
        Returns the goal_hash of the associated Goal domain object or metadata.
        """
        if self.goal_domain is not None:
            return self.goal_domain.goal_hash
        if "goal_hash" in self.metadata and isinstance(self.metadata["goal_hash"], str):
            return self.metadata["goal_hash"]
        return None


    def to_task_tree(self, project_id: str = "default_project") -> Any:
        """Adapter method converting StructuredPlan DTO into a canonical domain TaskTree."""
        from ada.domain.task_tree import TaskTree
        tree = TaskTree()
        for step in self.steps:
            tree.add_task(step.to_task(project_id=project_id))
        return tree

    def to_dict(self) -> Dict[str, Any]:
        """Serializes StructuredPlan to a JSON-safe dictionary."""
        resolved_intent_id = self.intent_id or (self.execution_intent.intent_id if self.execution_intent else "")
        d = {
            "plan_id": self.plan_id,
            "intent_id": resolved_intent_id,
            "goal": self.goal,
            "steps": [s.to_dict() for s in self.steps],
            "state": self.state.value if isinstance(self.state, Enum) else str(self.state),
            "revision": self.revision,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "revisions": [r.to_dict() for r in self.revisions],
            "metadata": dict(self.metadata),
        }
        if self.execution_intent is not None:
            d["execution_intent"] = self.execution_intent.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StructuredPlan":
        """Deserializes StructuredPlan from a dictionary."""
        state_val = data.get("state", PlanState.DRAFT.value)
        try:
            state = PlanState(state_val)
        except ValueError:
            state = PlanState.DRAFT

        steps = [PlanStep.from_dict(sd) for sd in data.get("steps", [])]
        revisions = [PlanRevision.from_dict(rd) for rd in data.get("revisions", [])]

        raw_intent = data.get("execution_intent")
        intent_obj = None
        if isinstance(raw_intent, dict):
            intent_obj = ExecutionIntent.from_dict(raw_intent)
        elif isinstance(raw_intent, ExecutionIntent):
            intent_obj = raw_intent
        elif "metadata" in data and isinstance(data["metadata"], dict) and "execution_intent" in data["metadata"]:
            meta_intent = data["metadata"]["execution_intent"]
            if isinstance(meta_intent, dict):
                intent_obj = ExecutionIntent.from_dict(meta_intent)
            elif isinstance(meta_intent, ExecutionIntent):
                intent_obj = meta_intent

        resolved_intent_id = str(data.get("intent_id", "")).strip()
        if not resolved_intent_id and intent_obj:
            resolved_intent_id = intent_obj.intent_id

        return cls(
            plan_id=str(data["plan_id"]),
            goal=str(data.get("goal", "")),
            intent_id=resolved_intent_id,
            steps=steps,
            state=state,
            revision=int(data.get("revision", 0)),
            created_at=data.get("created_at", datetime.now(timezone.utc).isoformat()),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
            revisions=revisions,
            metadata=dict(data.get("metadata", {})),
            execution_intent=intent_obj,
        )


@dataclass(frozen=True)
class AuthorizedPlanScope:
    """
    Immutable plan authorization scope established by PlanValidator.
    Defines the upper bound of tools, paths, and step limits authorized for a plan.
    Satisfies AuthorizedPlanScope ⊆ ExecutionIntent.
    Identity tuple: (intent_id, plan_id, plan_revision).
    """
    plan_id: str
    intent_id: str
    authorized_tools: FrozenSet[str]
    authorized_paths: FrozenSet[str]
    max_steps_authorized: int
    plan_revision: int = 0
    authorized_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "intent_id": self.intent_id,
            "plan_revision": self.plan_revision,
            "authorized_tools": list(self.authorized_tools),
            "authorized_paths": list(self.authorized_paths),
            "max_steps_authorized": self.max_steps_authorized,
            "authorized_at": self.authorized_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AuthorizedPlanScope":
        return cls(
            plan_id=str(data["plan_id"]),
            intent_id=str(data.get("intent_id", "")),
            plan_revision=int(data.get("plan_revision", 0)),
            authorized_tools=frozenset(data.get("authorized_tools", [])),
            authorized_paths=frozenset(data.get("authorized_paths", [])),
            max_steps_authorized=int(data.get("max_steps_authorized", 10)),
            authorized_at=str(data.get("authorized_at", datetime.now(timezone.utc).isoformat())),
        )



@dataclass(frozen=True)
class PlanAuthorizedScope:
    """
    Immutable authorization ceiling established upon human plan approval.
    Defines the upper bound of target paths and mutating tools permissible
    during plan execution and replanning.
    """
    authorized_paths: FrozenSet[str]
    authorized_mutating_tools: FrozenSet[str]
    initial_request_id: str
    plan_id: str


# Canonical direct alias
Plan = StructuredPlan

__all__ = [
    "Plan",
    "StructuredPlan",
    "PlanStep",
    "PlanState",
    "PlanStepState",
    "PlanRevision",
    "AuthorizedPlanScope",
    "PlanAuthorizedScope",
]
