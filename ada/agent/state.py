from dataclasses import dataclass, field
from typing import Any

from ada.agent.events import AgentEvent, AgentTermination


@dataclass
class AgentState:
    session_id: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    consecutive_errors: int = 0
    cancelled: bool = False
    events: list[AgentEvent] = field(default_factory=list)
    termination: AgentTermination | None = None
    tool_call_signatures: dict[str, int] = field(default_factory=dict)
    verification_evidence: list[dict[str, Any]] = field(default_factory=list)

    def cancel(self) -> None:
        self.cancelled = True

    def record_evidence(self, evidence: dict[str, Any]) -> None:
        self.verification_evidence.append(evidence)
