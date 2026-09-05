from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from ada.security.capabilities import Capability


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    capability: Capability
    executor: Any
    requires_approval: Callable[[dict[str, Any]], bool] | None = None

    @property
    def schema(self) -> dict[str, Any]:
        """Backward-compatible alias for the original prototype API."""
        return self.input_schema

    def definition(self) -> dict[str, Any]:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.input_schema}}
