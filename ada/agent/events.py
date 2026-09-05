from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class AgentEvent:
    type: str
    message: str = ""
    data: dict[str, Any] | None = None
    created_at: str = ""

    @classmethod
    def make(cls, event_type: str, message: str = "", data: dict[str, Any] | None = None) -> "AgentEvent":
        return cls(event_type, message, data, datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class AgentTermination:
    reason: str
    recoverable: bool
    iteration: int
    errors: int = 0
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "recoverable": self.recoverable,
            "iteration": self.iteration,
            "errors": self.errors,
            "detail": self.detail,
        }
