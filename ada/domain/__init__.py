"""
ADA 0.4 Canonical Domain Package
Contains core domain entities: Task, TaskTree, SessionState.
"""

from ada.domain.task import Task, TaskPriority, TaskStatus
from ada.domain.task_tree import TaskTree
from ada.domain.session import SessionState

__all__ = [
    "Task",
    "TaskStatus",
    "TaskPriority",
    "TaskTree",
    "SessionState",
]
