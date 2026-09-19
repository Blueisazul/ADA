"""
ADA 0.4 Runtime Action & Observation Models.
Establishes explicit, immutable action requests and execution observations
to separate decision-making from physical runtime execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional
import uuid


@dataclass
class AgentAction:
    """Action requested by Agent to be executed by Runtime."""
    action_id: str
    tool_name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @classmethod
    def create(
        cls,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        action_id: Optional[str] = None,
    ) -> AgentAction:
        """Factory method to create a new AgentAction."""
        aid = action_id or f"act_{uuid.uuid4().hex[:12]}"
        return cls(action_id=aid, tool_name=tool_name, arguments=dict(arguments or {}))


@dataclass
class RuntimeObservation:
    """Observation returned by Runtime to Agent after action execution."""
    action_id: str
    tool_name: str
    success: bool
    output: str = ""
    error: Optional[str] = None
    error_type: Optional[str] = None
    duration_ms: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Returns JSON-safe dictionary representation of observation."""
        return {
            "action_id": self.action_id,
            "tool_name": self.tool_name,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "error_type": self.error_type,
            "duration_ms": self.duration_ms,
            "metadata": {
                k: v for k, v in self.metadata.items() if not k.startswith("_")
            },
        }


@dataclass(frozen=True)
class ApprovedExecutionRequest:
    """
    Typed, immutable request representing a tool operation that has passed
    all governance checks (identity, validation, policy, approval, pre-checkpoint)
    in ToolDispatcher and is ready for physical execution by ExecutionRuntime.
    """
    action: AgentAction
    definition: Any
    handler: Any
    arguments: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
