# type: ignore
"""
Phase 24 / ADA 0.5 Compatibility Facade: Planning Models.
Canonical models have moved to ada.domain.plan.
This module re-exports them for backward compatibility.
"""

from ada.domain.plan import (
    Plan,
    StructuredPlan,
    PlanStep,
    PlanState,
    PlanStepState,
    PlanRevision,
    AuthorizedPlanScope,
    PlanAuthorizedScope,
)


class PlanValidationError(ValueError):
    """Raised when a plan fails structural, DAG, tool, or path validation."""
    pass


class GoalDriftError(PlanValidationError):
    """Raised when a replan modifies the immutable Goal definition or goal_hash."""
    pass


class PlanExecutionError(RuntimeError):
    """Raised when a critical error occurs during plan execution."""
    pass



__all__ = [
    "Plan",
    "StructuredPlan",
    "PlanStep",
    "PlanState",
    "PlanStepState",
    "PlanRevision",
    "AuthorizedPlanScope",
    "PlanAuthorizedScope",
    "PlanValidationError",
    "GoalDriftError",
    "PlanExecutionError",
]
