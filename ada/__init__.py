"""ADA AI Agent Framework."""

from ada.executor import TaskExecutionError, TaskExecutionRequest, TaskExecutionResult, TaskExecutor
from ada.orchestrator import OrchestrationResult, OrchestrationStatus, OrchestratorConfig, ProjectOrchestrator
from ada.planner import Plan, Planner, PlanStatus, PlanStep
from ada.project import ComponentType, Project, ProjectComponent, ProjectStatus
from ada.task import Task, TaskPriority, TaskStatus
from ada.verification import (
    BaseVerificationCheck,
    CommandCheck,
    DirectoryExistsCheck,
    ExecutionCheck,
    FileContainsCheck,
    FileExistsCheck,
    VerificationCheckResult,
    VerificationEngine,
    VerificationResult,
    VerificationSpec,
    VerificationStatus,
)

__version__ = "0.1.0"

__all__ = [
    "Project",
    "ProjectComponent",
    "ProjectStatus",
    "ComponentType",
    "Task",
    "TaskStatus",
    "TaskPriority",
    "Plan",
    "Planner",
    "PlanStatus",
    "PlanStep",
    "TaskExecutor",
    "TaskExecutionRequest",
    "TaskExecutionResult",
    "TaskExecutionError",
    "VerificationEngine",
    "VerificationResult",
    "VerificationStatus",
    "VerificationSpec",
    "VerificationCheckResult",
    "BaseVerificationCheck",
    "ExecutionCheck",
    "FileExistsCheck",
    "DirectoryExistsCheck",
    "FileContainsCheck",
    "CommandCheck",
    "ProjectOrchestrator",
    "OrchestratorConfig",
    "OrchestrationResult",
    "OrchestrationStatus",
    "__version__",
]
