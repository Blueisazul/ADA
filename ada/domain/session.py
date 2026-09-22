"""
Canonical SessionState Domain Model for ADA 0.4.
Represents multi-turn conversation state, workspace binding, execution mode,
and active TaskTree without coupling to SQLite, LLMs, or CLI UI components.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from ada.domain.task_tree import TaskTree


class SessionState:
    """
    Canonical Aggregate Domain Entity representing the state of an ADA session.
    Agnostic of persistence drivers, UI frameworks, or provider protocols.
    """

    def __init__(
        self,
        session_id: str,
        workspace_path: str = "",
        active_mode: str = "CODE",
        messages: Optional[List[Dict[str, Any]]] = None,
        task_tree: Optional[TaskTree] = None,
        metadata: Optional[Dict[str, Any]] = None,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> None:
        if not session_id or not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id cannot be empty")

        now_iso = datetime.now(timezone.utc).isoformat()

        self.session_id: str = session_id.strip()
        self.workspace_path: str = workspace_path or ""
        self.active_mode: str = active_mode or "CODE"
        self.messages: List[Dict[str, Any]] = list(messages or [])
        self.task_tree: Optional[TaskTree] = task_tree
        self.metadata: Dict[str, Any] = dict(metadata or {})
        self.created_at: str = created_at or now_iso
        self.updated_at: str = updated_at or self.created_at

    def touch(self) -> None:
        """Updates the updated_at timestamp."""
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def add_message(self, role: str, content: Optional[str], **kwargs: Any) -> Dict[str, Any]:
        """Appends a new message to conversation history."""
        msg: Dict[str, Any] = {"role": role, "content": content}
        msg.update(kwargs)
        self.messages.append(msg)
        self.touch()
        return msg

    def set_task_tree(self, task_tree: TaskTree) -> None:
        """Binds a TaskTree to the session state."""
        if not isinstance(task_tree, TaskTree):
            raise TypeError(f"Expected TaskTree instance, got {type(task_tree).__name__}")
        self.task_tree = task_tree
        self.touch()

    @property
    def active_plan(self) -> Any:
        from ada.domain.plan import StructuredPlan
        val = self.metadata.get("active_plan")
        if isinstance(val, StructuredPlan):
            return val
        if isinstance(val, dict):
            try:
                plan = StructuredPlan.from_dict(val)
                self.metadata["active_plan"] = plan
                return plan
            except Exception:
                return None
        return None

    @active_plan.setter
    def active_plan(self, plan: Any) -> None:
        if plan is None:
            self.metadata.pop("active_plan", None)
        else:
            self.metadata["active_plan"] = plan

    @property
    def execution_intent(self) -> Any:
        from ada.domain.intent import ExecutionIntent
        val = self.metadata.get("execution_intent")
        if isinstance(val, ExecutionIntent):
            return val
        if isinstance(val, dict):
            try:
                intent = ExecutionIntent.from_dict(val)
                self.metadata["execution_intent"] = intent
                return intent
            except Exception:
                return None
        return None

    @execution_intent.setter
    def execution_intent(self, intent: Any) -> None:
        if intent is None:
            self.metadata.pop("execution_intent", None)
        else:
            self.metadata["execution_intent"] = intent

    def to_dict(self) -> Dict[str, Any]:
        """Serializes SessionState to a JSON-compatible dictionary."""
        return {
            "session_id": self.session_id,
            "workspace_path": self.workspace_path,
            "active_mode": self.active_mode,
            "messages": list(self.messages),
            "task_tree": self.task_tree.to_dict() if self.task_tree else None,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> SessionState:
        """Deserializes SessionState from a dictionary."""
        if not isinstance(data, dict):
            raise TypeError("SessionState dictionary data must be a dict")

        tt_data = data.get("task_tree")
        task_tree = TaskTree.from_dict(tt_data) if tt_data else None

        return cls(
            session_id=str(data["session_id"]),
            workspace_path=str(data.get("workspace_path", "")),
            active_mode=str(data.get("active_mode", "CODE")),
            messages=list(data.get("messages", [])),
            task_tree=task_tree,
            metadata=dict(data.get("metadata", {})),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )

