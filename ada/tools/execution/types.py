from __future__ import annotations

import warnings
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ada.tools.execution.job import JobExecutionResult
    from ada.tools.execution.sandbox_manager import ExecutionSpec


class ExecutionMode(str, Enum):
    """
    Physical execution containment mode for OS process execution.
    Controls whether process is confined under AppContainer profile or host process mode.

    Security Contract:
    - SANDBOXED: Confined under AppContainer token + Win32 Job Object.
      Physically enforces OS-level network isolation (NetworkMode.DENY via absence of capability SIDs),
      filesystem ACL boundaries, and Job Object limits.
    - HOST_CONTAINED: Executed under host user token + Win32 Job Object.
      Physically enforces Job Object process/memory/output/timeout limits.
      NOTE: NetworkMode.DENY is NOT physically enforced at the OS level by the HOST_CONTAINED substrate.
    """
    SANDBOXED = "sandboxed"
    HOST_CONTAINED = "host_contained"
    # Deprecated alias for HOST_CONTAINED
    HOST_INTERPRETER_EXCEPTIONAL = "host_interpreter_exceptional"

    @classmethod
    def from_str(cls, value: str | ExecutionMode) -> ExecutionMode:
        if isinstance(value, cls):
            return value
        val_str = str(value).lower().strip()
        if val_str == "host_interpreter_exceptional":
            warnings.warn(
                "ExecutionMode.HOST_INTERPRETER_EXCEPTIONAL is deprecated; use ExecutionMode.HOST_CONTAINED instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            return cls.HOST_CONTAINED
        for mode in cls:
            if mode.value == val_str:
                return mode
        raise ValueError(f"Invalid ExecutionMode: {value!r}. Allowed: {[m.value for m in cls]}")


class ExecutionStatus(str, Enum):
    """
    Physical OS process execution termination status.
    Distinguishes process exit completion, wall-clock timeout, and active cancellation.
    """
    COMPLETED = "completed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


# Canonical alias for physical process execution result
# In 0.5-E.2-A.2, ExecutionResult is aliased to JobExecutionResult
from ada.tools.execution.job import JobExecutionResult as ExecutionResult


@runtime_checkable
class ExecutionSubstrate(Protocol):
    """
    Physical OS process execution substrate interface.
    Receives pre-authorized ExecutionSpec requests and executes OS processes physically
    under strict fail-closed process containment.
    Does NOT perform governance authorization or approval checks.

    Security Boundaries:
    - ExecutionMode.SANDBOXED physically enforces OS network blocking via AppContainer.
    - ExecutionMode.HOST_CONTAINED physically enforces Job Object process/memory limits, but
      NetworkMode.DENY is a declarative spec NOT physically enforced at the OS level by HOST_CONTAINED.
    """

    def execute(
        self,
        request: ExecutionSpec,
        cancellation_signal: Optional[Any] = None,
    ) -> ExecutionResult:
        ...


__all__ = [
    "ExecutionMode",
    "ExecutionStatus",
    "ExecutionResult",
    "ExecutionSubstrate",
]
