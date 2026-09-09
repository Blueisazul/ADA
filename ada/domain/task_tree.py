"""
Canonical TaskTree Domain Model for ADA 0.4.
Encapsulates task nodes, parent-child hierarchies, DAG dependency relationships,
and ready-state evaluations without any execution, LLM, or runtime dependencies.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set
from ada.domain.task import Task, TaskStatus


class TaskTree:
    """
    Pure Domain Entity representing a collection of Tasks organized in a DAG hierarchy.
    Does NOT contain orchestrator execution logic, network tools, or LLM code.
    """

    def __init__(
        self,
        root_task_id: Optional[str] = None,
        tasks: Optional[List[Task]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.root_task_id: Optional[str] = root_task_id
        self._nodes: Dict[str, Task] = {}
        self.metadata: Dict[str, Any] = dict(metadata or {})

        if tasks:
            for task in tasks:
                self.add_task(task)

    @property
    def tasks(self) -> List[Task]:
        """Returns sorted list of all tasks in the tree."""
        return sorted(list(self._nodes.values()), key=lambda t: t.id)

    def add_task(self, task: Task, parent_id: Optional[str] = None) -> None:
        """Adds a Task to the tree and establishes optional parent-child relationship."""
        if not isinstance(task, Task):
            raise TypeError(f"Expected Task instance, got {type(task).__name__}")
        
        if parent_id:
            if parent_id not in self._nodes and parent_id != self.root_task_id:
                raise KeyError(f"Parent task '{parent_id}' not found in TaskTree")
            task.parent_id = parent_id

        self._nodes[task.id] = task

        if self.root_task_id is None and not task.parent_id:
            self.root_task_id = task.id

        if self.has_cycles():
            del self._nodes[task.id]
            raise ValueError(f"Adding task '{task.id}' introduces a cycle into TaskTree")

    def get_task(self, task_id: str) -> Optional[Task]:
        """Retrieves a task by ID."""
        clean_id = str(task_id).strip()
        return self._nodes.get(clean_id)

    def get_children(self, parent_task_id: str) -> List[Task]:
        """Returns all direct child tasks for a given parent ID."""
        clean_id = str(parent_task_id).strip()
        children = [t for t in self._nodes.values() if t.parent_id == clean_id]
        return sorted(children, key=lambda t: t.id)

    def get_ready_tasks(self) -> List[Task]:
        """
        Returns PENDING or READY tasks whose dependencies are ALL COMPLETED,
        sorted deterministically by ID.
        """
        completed_ids = {t.id for t in self._nodes.values() if t.status == TaskStatus.COMPLETED}
        ready: List[Task] = []
        for task in self._nodes.values():
            if task.status in (TaskStatus.PENDING, TaskStatus.READY):
                if all(dep in completed_ids for dep in task.dependencies):
                    ready.append(task)
        return sorted(ready, key=lambda t: t.id)

    def mark_completed(self, task_id: str, result: Optional[str] = None) -> None:
        """Marks a task as COMPLETED and sets its result summary."""
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task '{task_id}' not found in TaskTree")

        if task.status != TaskStatus.RUNNING:
            task.set_status(TaskStatus.RUNNING)
        task.set_status(TaskStatus.COMPLETED)
        if result:
            task.result_summary = result

    def mark_failed(self, task_id: str, error: Optional[str] = None) -> None:
        """
        Marks a task as FAILED and sets its error detail.
        Automatically updates dependent PENDING/READY tasks to BLOCKED.
        """
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task '{task_id}' not found in TaskTree")

        if task.status != TaskStatus.RUNNING:
            task.set_status(TaskStatus.RUNNING)
        task.set_status(TaskStatus.FAILED)
        if error:
            task.last_error = error

        self._update_blocked_tasks()

    def _update_blocked_tasks(self) -> None:
        """Marks tasks as BLOCKED if any of their upstream dependencies failed or are blocked."""
        failed_or_blocked_ids = {
            t.id for t in self._nodes.values()
            if t.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED)
        }
        changed = True
        while changed:
            changed = False
            for task in self._nodes.values():
                if task.status in (TaskStatus.PENDING, TaskStatus.READY):
                    if any(dep in failed_or_blocked_ids for dep in task.dependencies):
                        task.set_status(TaskStatus.BLOCKED)
                        failed_or_blocked_ids.add(task.id)
                        changed = True

    def has_cycles(self) -> bool:
        """Performs a deterministic DFS cycle check over dependencies."""
        visited: Set[str] = set()
        rec_stack: Set[str] = set()

        def dfs(node: str) -> bool:
            visited.add(node)
            rec_stack.add(node)
            task = self._nodes.get(node)
            if task:
                for dep in task.dependencies:
                    if dep not in visited:
                        if dfs(dep):
                            return True
                    elif dep in rec_stack:
                        return True
            rec_stack.remove(node)
            return False

        for tid in sorted(self._nodes.keys()):
            if tid not in visited:
                if dfs(tid):
                    return True
        return False

    def to_dict(self) -> Dict[str, Any]:
        """Serializes TaskTree to a JSON-compatible dictionary."""
        return {
            "root_task_id": self.root_task_id,
            "tasks": [t.to_dict() for t in self.tasks],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TaskTree:
        """Deserializes TaskTree from a dictionary."""
        if not isinstance(data, dict):
            raise TypeError("TaskTree dictionary data must be a dict")

        tasks = [Task.from_dict(td) for td in data.get("tasks", [])]
        root_id = data.get("root_task_id")
        return cls(root_task_id=root_id, tasks=tasks, metadata=dict(data.get("metadata", {})))
