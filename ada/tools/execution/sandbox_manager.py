"""
SandboxManager for ADA (Phase 10B.6).

Unified high-level execution manager for sandboxed process execution on Windows.
Combines AppContainer OS-level isolation (AppContainerSandbox), ACL workspace permission grants,
and Job Object process containment (Win32JobManager) under strict fail-closed policies.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import subprocess
import sys
from typing import Any, Sequence

from ada.tools.execution.job import JobExecutionResult, JobLimits, Win32JobManager
from ada.tools.execution.sandbox import (
    AppContainerSandbox,
    NetworkMode,
    SandboxConfigurationError,
    SandboxCreationError,
    SandboxError,
    SandboxPolicy,
    SandboxStartupError,
)

logger = logging.getLogger(__name__)


from ada.tools.execution.types import ExecutionMode
from ada.tools.execution.sandbox import IsolationProfile
from ada.tools.execution.substrate import (
    ExecutionSubstrate,
    LinuxSandboxSubstrate,
    WindowsSandboxSubstrate,
    select_substrate,
)


@dataclass(frozen=True)
class ExecutionSpec:
    """
    Unified physical execution specification for external process execution.

    Physical OS Security Boundaries:
    - execution_mode=SANDBOXED: Physical OS isolation via AppContainer + Win32 Job Object.
      NetworkMode.DENY is physically enforced by OS capability SID revocation.
    - execution_mode=HOST_CONTAINED: Physical process containment via Win32 Job Object.
      NetworkMode.DENY is a declarative specification and is NOT physically enforced
      at the OS level by the HOST_CONTAINED substrate.
    """

    executable: str
    arguments: tuple[str, ...] = ()
    cwd: Path = Path("workspace")
    env: dict[str, str] | None = None
    timeout_seconds: float = 30.0
    max_output_chars: int = 20_000
    network_mode: NetworkMode | str = NetworkMode.DENY
    max_processes: int | None = None
    max_memory_bytes: int | None = None
    execution_mode: ExecutionMode | str = ExecutionMode.SANDBOXED
    cancellation_signal: Any = None

    def __init__(
        self,
        executable: str,
        arguments: tuple[str, ...] | list[str] = (),
        cwd: Path | str = Path("workspace"),
        env: dict[str, str] | None = None,
        timeout_seconds: float = 30.0,
        max_output_chars: int = 20_000,
        network_mode: NetworkMode | str = NetworkMode.DENY,
        max_processes: int | None = None,
        max_memory_bytes: int | None = None,
        execution_mode: ExecutionMode | str = ExecutionMode.SANDBOXED,
        cancellation_signal: Any = None,
    ) -> None:
        if not executable:
            raise ValueError("Executable path cannot be empty")
        if timeout_seconds <= 0:
            raise ValueError("Timeout seconds must be positive (> 0)")
        if max_output_chars <= 0:
            raise ValueError("Max output chars must be positive (> 0)")

        mode = NetworkMode.from_str(network_mode)
        ex_mode = ExecutionMode.from_str(execution_mode)

        object.__setattr__(self, "executable", executable)
        object.__setattr__(self, "arguments", tuple(arguments))
        object.__setattr__(self, "cwd", Path(cwd).resolve())
        object.__setattr__(self, "env", env)
        object.__setattr__(self, "timeout_seconds", timeout_seconds)
        object.__setattr__(self, "max_output_chars", max_output_chars)
        object.__setattr__(self, "network_mode", mode)
        object.__setattr__(self, "max_processes", max_processes)
        object.__setattr__(self, "max_memory_bytes", max_memory_bytes)
        object.__setattr__(self, "execution_mode", ex_mode)
        object.__setattr__(self, "cancellation_signal", cancellation_signal)

    @property
    def sandbox_enabled(self) -> bool:
        return self.execution_mode == ExecutionMode.SANDBOXED


class SandboxManager:
    """
    High-level multiplatform manager coordinating ExecutionSubstrate backends:
    - Windows: AppContainerSandbox + ACL grants + Win32JobManager.
    - Linux: bubblewrap (bwrap) namespace isolation (SANDBOXED, fail-closed)
      or POSIX process-group + resource limits (HOST_CONTAINED).
    """

    def __init__(
        self,
        default_workspace: Path | None = None,
        substrate: ExecutionSubstrate | None = None,
    ) -> None:
        self._default_workspace = Path(default_workspace).resolve() if default_workspace else None
        self._substrate = substrate

    def execute(self, spec: ExecutionSpec, cancellation_signal: Any = None) -> JobExecutionResult:
        """
        Executes an external process under the platform's fail-closed ExecutionSubstrate.
        """
        active_substrate = self._substrate if self._substrate is not None else select_substrate()
        return active_substrate.execute(spec, cancellation_signal=cancellation_signal)

    @classmethod
    def run_command(
        cls,
        executable: str,
        arguments: Sequence[str] = (),
        cwd: Path = Path("workspace"),
        env: dict[str, str] | None = None,
        timeout_seconds: float = 30.0,
        max_output_chars: int = 20_000,
        network_mode: NetworkMode | str = NetworkMode.DENY,
        max_processes: int | None = None,
        execution_mode: ExecutionMode | str = ExecutionMode.SANDBOXED,
        cancellation_signal: Any = None,
    ) -> JobExecutionResult:
        """Convenience method for executing a sandboxed or host_contained command."""
        spec = ExecutionSpec(
            executable=executable,
            arguments=tuple(arguments),
            cwd=cwd,
            env=env,
            timeout_seconds=timeout_seconds,
            max_output_chars=max_output_chars,
            network_mode=network_mode,
            max_processes=max_processes,
            execution_mode=execution_mode,
        )
        manager = cls()
        return manager.execute(spec, cancellation_signal=cancellation_signal)
