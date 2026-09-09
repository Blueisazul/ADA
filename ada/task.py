"""
Task Model for ADA (Phase 11.2 & ADA 0.4 Canonical Domain Integration).

Re-exports canonical Task, TaskStatus, and TaskPriority from ada.domain.task
to maintain 100% backward compatibility for existing callers.
"""

from ada.domain.task import Task, TaskPriority, TaskStatus

__all__ = ["Task", "TaskStatus", "TaskPriority"]
