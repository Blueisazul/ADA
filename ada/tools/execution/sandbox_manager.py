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


@dataclass(frozen=True)
class ExecutionSpec:
    """Unified specification for external process execution."""

    executable: str
    arguments: tuple[str, ...] = ()
    cwd: Path = Path("workspace")
    env: dict[str, str] | None = None
    timeout_seconds: float = 30.0
    max_output_chars: int = 20_000
    network_mode: NetworkMode | str = NetworkMode.DENY
    max_processes: int | None = None
    sandbox_enabled: bool = True

    def __post_init__(self) -> None:
        if not self.executable:
            raise ValueError("Executable path cannot be empty")
        if self.timeout_seconds <= 0:
            raise ValueError("Timeout seconds must be positive (> 0)")
        if self.max_output_chars <= 0:
            raise ValueError("Max output chars must be positive (> 0)")

        # Ensure network_mode is valid NetworkMode enum
        mode = NetworkMode.from_str(self.network_mode)
        object.__setattr__(self, "network_mode", mode)
        object.__setattr__(self, "cwd", Path(self.cwd).resolve())


class SandboxManager:
    """High-level manager coordinating AppContainerSandbox, ACL grants, and Win32JobManager."""

    def __init__(self, default_workspace: Path | None = None) -> None:
        self._default_workspace = Path(default_workspace).resolve() if default_workspace else None

    def execute(self, spec: ExecutionSpec, cancellation_signal: Any = None) -> JobExecutionResult:
        """
        Executes an external process under combined AppContainer and Job Object confinement on Windows.
        Maintains strict fail-closed guarantees across all stages.
        """
        if sys.platform != "win32":
            raise NotImplementedError("SandboxManager OS-level isolation is Windows-specific")

        # 1. Construct SandboxPolicy
        policy = SandboxPolicy(
            enabled=spec.sandbox_enabled,
            network_mode=spec.network_mode,
            workspace_path=spec.cwd,
        )

        # 2. Setup JobLimits
        limits = JobLimits(
            kill_on_close=True,
            max_processes=spec.max_processes,
        )

        # 3. Setup AppContainerSandbox
        sandbox = AppContainerSandbox(policy=policy) if spec.sandbox_enabled else None
        ace_granted = False
        sid_str = None

        try:
            if sandbox:
                sandbox.prepare()
                sid_str = sandbox.sid_string
                # Grant temporary ACE on workspace for AppContainer SID
                if sid_str and spec.cwd.exists() and spec.cwd.is_dir():
                    res_grant = subprocess.run(
                        ["icacls", str(spec.cwd), "/grant", f"*{sid_str}:(OI)(CI)(F)"],
                        capture_output=True,
                        text=True,
                    )
                    if res_grant.returncode == 0:
                        ace_granted = True
                    else:
                        logger.warning("icacls grant returned non-zero exit code: %s", res_grant.stderr)

            # 4. Execute inside Job Object
            with Win32JobManager(limits=limits) as job:
                return job.execute_process(
                    executable=spec.executable,
                    arguments=list(spec.arguments),
                    cwd=spec.cwd,
                    env=spec.env,
                    timeout_seconds=spec.timeout_seconds,
                    max_output_chars=spec.max_output_chars,
                    sandbox=sandbox,
                    cancellation_signal=cancellation_signal,
                )

        finally:
            if ace_granted and sid_str and spec.cwd.exists():
                try:
                    subprocess.run(
                        ["icacls", str(spec.cwd), "/remove", f"*{sid_str}"],
                        capture_output=True,
                        text=True,
                    )
                except Exception as e:
                    logger.warning("Failed to remove ACE for %s: %s", sid_str, e)

            if sandbox:
                try:
                    sandbox.cleanup()
                except Exception as e:
                    logger.warning("Failed cleaning up sandbox: %s", e)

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
        sandbox_enabled: bool = True,
        cancellation_signal: Any = None,
    ) -> JobExecutionResult:
        """Convenience method for executing a sandboxed command."""
        spec = ExecutionSpec(
            executable=executable,
            arguments=tuple(arguments),
            cwd=cwd,
            env=env,
            timeout_seconds=timeout_seconds,
            max_output_chars=max_output_chars,
            network_mode=network_mode,
            max_processes=max_processes,
            sandbox_enabled=sandbox_enabled,
        )
        manager = cls()
        return manager.execute(spec, cancellation_signal=cancellation_signal)
