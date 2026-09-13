"""
Routing policy and conversational context helpers for ADA 0.3.
Decides whether a prompt should use direct chat (AgentLoop) or planned task execution (PlanDrivenOrchestrator).
"""

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Dict, List, Optional, Tuple, Union
from ada.agent.state import AgentState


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

    def __post_init__(self) -> None:
        if not isinstance(self.mode, IntentMode):
            object.__setattr__(self, "mode", IntentMode(self.mode))
        if isinstance(self.target_paths, (list, set)):
            object.__setattr__(self, "target_paths", tuple(str(p) for p in self.target_paths))

    @classmethod
    def analysis_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.ANALYSIS_ONLY,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=False,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def propose_only(
        cls,
        target_paths: Tuple[str, ...] = (),
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.PROPOSE_ONLY,
            read_only=True,
            mutation_allowed=False,
            approval_required=False,
            test_allowed=False,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def mutation_gated(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.MUTATION_GATED,
            read_only=False,
            mutation_allowed=True,
            approval_required=True,
            test_allowed=test_allowed,
            destructive_allowed=False,
            target_paths=tuple(target_paths),
            source=source,
        )

    @classmethod
    def direct_execution(
        cls,
        target_paths: Tuple[str, ...] = (),
        test_allowed: bool = True,
        destructive_allowed: bool = False,
        source: str = "deterministic_rule",
    ) -> "ExecutionIntent":
        return cls(
            mode=IntentMode.DIRECT_EXECUTION,
            read_only=False,
            mutation_allowed=True,
            approval_required=False,
            test_allowed=test_allowed,
            destructive_allowed=destructive_allowed,
            target_paths=tuple(target_paths),
            source=source,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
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
        return cls(
            mode=mode,
            read_only=bool(data.get("read_only", False)),
            mutation_allowed=bool(data.get("mutation_allowed", True)),
            approval_required=bool(data.get("approval_required", False)),
            test_allowed=bool(data.get("test_allowed", True)),
            destructive_allowed=bool(data.get("destructive_allowed", False)),
            target_paths=paths,
            source=str(data.get("source", "deterministic_rule")),
        )


def should_plan(prompt: str) -> bool:
    """
    Simple, conservative policy to decide whether a prompt requires task planning.

    Returns True for engineering/action tasks (inspecting, modifying, fixing,
    implementing, running tests, refactoring, working on files/code).
    Returns False for direct conversational queries (questions, greetings, explanations).
    """
    if not prompt or not prompt.strip():
        return False

    p = prompt.lower().strip()

    # Direct conversational signals -> AgentLoop
    chat_patterns = (
        "hola", "hello", "hi", "quien eres", "quién eres", "who are you",
        "que puedes hacer", "qué puedes hacer", "what can you do",
        "gracias", "thanks", "thank you", "adios", "chau", "bye",
    )
    if any(p == cp or p.startswith(cp + " ") or p.endswith(" " + cp) for cp in chat_patterns):
        action_overrides = ("arregla", "fix", "corrige", "modifica", "implementa", "crea", "run", "test", "ejecuta")
        if not any(w in p for w in action_overrides):
            return False

    action_keywords = (
        "corrige", "corregir", "fix", "arregla", "arreglar", "repair",
        "implementa", "implementar", "implement", "crea", "crear", "create",
        "modifica", "modificar", "modify", "refactor", "refactora",
        "agrega", "agregar", "add", "elimina", "eliminar", "remove",
        "ejecuta los tests", "ejecutar tests", "run tests", "test",
        "inspecciona", "inspeccionar", "inspect", "analiza", "analizar", "analyze",
        "patch", "parche", "escribe", "escribir", "write",
    )

    for kw in action_keywords:
        if kw in p:
            return True

    # Match actual filenames or file paths with standard code extensions (e.g. calculator.py, src/app.js)
    if re.search(r"\b[\w/\\-]+\.(?:py|json|txt|md|sh|js|ts|html|css)\b", p, re.IGNORECASE):
        return True

    return False


def extract_conversation_context(state: Optional[AgentState], max_messages: int = 6) -> str:
    """
    Extracts recent user and assistant text messages from AgentState to pass
    as context summary to QwenPlanner without introducing a parallel memory store.
    """
    if not state or not state.messages:
        return ""

    recent = [
        m for m in state.messages
        if m.get("role") in ("user", "assistant") and m.get("content")
    ]
    recent = recent[-max_messages:]
    if not recent:
        return ""

    lines = []
    for msg in recent:
        role = msg["role"].capitalize()
        content = str(msg["content"]).strip()
        lines.append(f"{role}: {content}")
    return "\n".join(lines)
