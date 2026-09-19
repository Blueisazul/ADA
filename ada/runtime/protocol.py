"""
ADA 0.4 Runtime Protocol Contract.
Defines the abstract interface for action execution runtimes.
"""

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable
from ada.runtime.action import AgentAction, ApprovedExecutionRequest, RuntimeObservation


@runtime_checkable
class ExecutionRuntime(Protocol):
    """Protocol contract for physical action execution environments."""

    def execute_approved(
        self,
        request: ApprovedExecutionRequest,
        cancellation_signal: Optional[Any] = None,
    ) -> RuntimeObservation:
        """Executes an ApprovedExecutionRequest physically and returns a RuntimeObservation."""
        ...

    def definitions(self) -> List[Dict[str, Any]]:
        """Returns registered tool definitions for model completion."""
        ...


# Backward-compatibility alias: RuntimeProtocol is ExecutionRuntime
RuntimeProtocol = ExecutionRuntime

__all__ = [
    "ExecutionRuntime",
    "RuntimeProtocol",
]
