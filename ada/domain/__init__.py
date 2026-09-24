"""
ADA 0.4 / 0.5 Canonical Domain Package
Contains core domain entities: Task, TaskTree, SessionState, ExecutionIntent, Plan, Project, Goal.
"""

from ada.domain.task import Task, TaskPriority, TaskStatus
from ada.domain.task_tree import TaskTree
from ada.domain.session import SessionState
from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import (
    Plan,
    StructuredPlan,
    PlanStep,
    PlanState,
    PlanStepState,
    PlanRevision,
    PlanAuthorizedScope,
)
from ada.domain.project import (
    Project,
    ProjectComponent,
    ProjectStatus,
    ComponentType,
)
from ada.domain.goal import (
    Goal,
    GoalStatus,
    AcceptanceCriterion,
    AcceptanceCriteriaType,
    CriterionStatus,
    CriterionEvaluation,
    RecommendedAction,
    GoalEvaluationResult,
)

__all__ = [
    "Task",
    "TaskStatus",
    "TaskPriority",
    "TaskTree",
    "SessionState",
    "ExecutionIntent",
    "IntentMode",
    "Plan",
    "StructuredPlan",
    "PlanStep",
    "PlanState",
    "PlanStepState",
    "PlanRevision",
    "PlanAuthorizedScope",
    "Project",
    "ProjectComponent",
    "ProjectStatus",
    "ComponentType",
    "Goal",
    "GoalStatus",
    "AcceptanceCriterion",
    "AcceptanceCriteriaType",
    "CriterionStatus",
    "CriterionEvaluation",
    "RecommendedAction",
    "GoalEvaluationResult",
]
