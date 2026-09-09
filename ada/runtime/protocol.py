"""
ADA 0.4 Runtime Protocol Contract.
Defines the abstract interface for action execution runtimes.
"""

from typing import Any, Dict, List, Protocol, runtime_checkable
from ada.runtime.action import AgentAction, RuntimeObservation


@runtime_checkable
class RuntimeProtocol(Protocol):
    """Protocol contract for action execution environments."""

    def execute_action(self, action: AgentAction) -> RuntimeObservation:
        """Executes an AgentAction and returns a RuntimeObservation."""
        ...

    def definitions(self) -> List[Dict[str, Any]]:
        """Returns registered tool definitions for model completion."""
        ...
