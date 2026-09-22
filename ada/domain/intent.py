"""
Canonical ExecutionIntent Domain Model for ADA 0.4.
Deterministic, immutable governance value object enforced prior to planning and execution.
Agnostic of LLMs, filesystem I/O, network, or persistence runtimes.
"""

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union


class IntentMode(str, Enum):
    """Canonical intent modes for ADA 0.4 execution governance."""
    ANALYSIS_ONLY = "ANALYSIS_ONLY"
    PROPOSE_ONLY = "PROPOSE_ONLY"
    MUTATION_GATED = "MUTATION_GATED"
    DIRECT_EXECUTION = "DIRECT_EXECUTION"


@dataclass(frozen=True)
class ExecutionIntent:
    """
    Deterministic conceptual model representing operational boundaries and governance rules.
    Immutable value object enforced prior to planning and tool execution.
    """
    mode: IntentMode
    read_only: bool
    mutation_allowed: bool
    approval_required: bool
    test_allowed: bool
    destructive_allowed: bool
    target_paths: Tuple[str, ...] = field(default_factory=tuple)
    source: str = "deterministic_rule"
    intent_id: str = field(default_factory=lambda: f"intent_{uuid.uuid4().hex[:8]}")

    def __post_init__(self) -> None:
        if not isinstance(self.mode, IntentMode):
            object.__setattr__(self, "mode", IntentMode(self.mode))
        if isinstance(self.target_paths, (list, set)):
            object.__setattr__(self, "target_paths", tuple(str(p) for p in self.target_paths))
        if not self.intent_id:
            object.__setattr__(self, "intent_id", f"intent_{uuid.uuid4().hex[:8]}")

    @classmethod
    def analysis_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
        intent_id: Optional[str] = None,
    ) -> "ExecutionIntent":
        kwargs: Dict[str, Any] = {
            "mode": IntentMode.ANALYSIS_ONLY,
            "read_only": True,
            "mutation_allowed": False,
            "approval_required": False,
            "test_allowed": False,
            "destructive_allowed": False,
            "target_paths": tuple(target_paths),
            "source": source,
        }
        if intent_id:
            kwargs["intent_id"] = intent_id
        return cls(**kwargs)

    @classmethod
    def propose_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
        intent_id: Optional[str] = None,
    ) -> "ExecutionIntent":
        kwargs: Dict[str, Any] = {
            "mode": IntentMode.PROPOSE_ONLY,
            "read_only": True,
            "mutation_allowed": False,
            "approval_required": False,
            "test_allowed": False,
            "destructive_allowed": False,
            "target_paths": tuple(target_paths),
            "source": source,
        }
        if intent_id:
            kwargs["intent_id"] = intent_id
        return cls(**kwargs)

    @classmethod
    def mutation_gated(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        source: str = "deterministic_rule",
        intent_id: Optional[str] = None,
    ) -> "ExecutionIntent":
        kwargs: Dict[str, Any] = {
            "mode": IntentMode.MUTATION_GATED,
            "read_only": False,
            "mutation_allowed": True,
            "approval_required": True,
            "test_allowed": test_allowed,
            "destructive_allowed": False,
            "target_paths": tuple(target_paths),
            "source": source,
        }
        if intent_id:
            kwargs["intent_id"] = intent_id
        return cls(**kwargs)

    @classmethod
    def direct_execution(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        destructive_allowed: bool = False,
        source: str = "deterministic_rule",
        intent_id: Optional[str] = None,
    ) -> "ExecutionIntent":
        kwargs: Dict[str, Any] = {
            "mode": IntentMode.DIRECT_EXECUTION,
            "read_only": False,
            "mutation_allowed": True,
            "approval_required": False,
            "test_allowed": test_allowed,
            "destructive_allowed": destructive_allowed,
            "target_paths": tuple(target_paths),
            "source": source,
        }
        if intent_id:
            kwargs["intent_id"] = intent_id
        return cls(**kwargs)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "mode": self.mode.value if isinstance(self.mode, Enum) else str(self.mode),
            "read_only": self.read_only,
            "mutation_allowed": self.mutation_allowed,
            "approval_required": self.approval_required,
            "test_allowed": self.test_allowed,
            "destructive_allowed": self.destructive_allowed,
            "target_paths": list(self.target_paths),
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionIntent":
        if not isinstance(data, dict):
            raise TypeError("ExecutionIntent dictionary data must be a dict")
        raw_mode = data.get("mode", IntentMode.DIRECT_EXECUTION.value)
        mode = IntentMode(raw_mode) if isinstance(raw_mode, str) else raw_mode
        paths = tuple(data.get("target_paths", []))
        intent_id = str(data.get("intent_id", f"intent_{uuid.uuid4().hex[:8]}"))
        return cls(
            mode=mode,
            read_only=bool(data.get("read_only", False)),
            mutation_allowed=bool(data.get("mutation_allowed", True)),
            approval_required=bool(data.get("approval_required", False)),
            test_allowed=bool(data.get("test_allowed", True)),
            destructive_allowed=bool(data.get("destructive_allowed", False)),
            target_paths=paths,
            source=str(data.get("source", "deterministic_rule")),
            intent_id=intent_id,
        )



__all__ = [
    "IntentMode",
    "ExecutionIntent",
]
