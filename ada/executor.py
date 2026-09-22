"""
Task Executor for ADA (Phase 11.4).

Executes individual Tasks in a controlled, fail-closed manner.
Delegates command execution strictly through existing safety layers:
- CommandSpec / execute_command
- GitTool
- SandboxManager (AppContainerSandbox + Win32JobManager)
- Policy / Approval / Audit

Does NOT invoke low-level process tools, OS system functions, or shell execution directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

from ada.task import TaskStatus, TaskPriority
from ada.tools.execution.command import ResourceLimits, CommandSpec, execute_command, CommandPolicyError

if TYPE_CHECKING:
    from ada.project import Project
    from ada.task import Task


class TaskExecutionError(Exception):
    """Raised when task execution fails at validation or setup level."""
    pass


@dataclass(frozen=True)
class TaskExecutionRequest:
    """Request specification for executing a task."""

    command: Tuple[str, ...]
    cwd: Optional[Path] = None
    timeout_seconds: float = 30.0
    network_mode: str = "deny"
    environment: Dict[str, str] = field(default_factory=dict)
    resource_limits: Optional[ResourceLimits] = None

    @classmethod
    def create(
        cls,
        command: Union[str, List[str], Tuple[str, ...]],
        cwd: Optional[Union[str, Path]] = None,
        timeout_seconds: float = 30.0,
        network_mode: str = "deny",
        environment: Optional[Dict[str, str]] = None,
        resource_limits: Optional[ResourceLimits] = None,
    ) -> TaskExecutionRequest:
        """Factory method to construct a validated TaskExecutionRequest."""
        if isinstance(command, str):
            if not command.strip():
                raise ValueError("Command string cannot be empty")
            cmd_tokens = tuple(command.strip().split())
        elif isinstance(command, (list, tuple)):
            if len(command) == 0:
                raise ValueError("Command list cannot be empty")
            if any(not isinstance(arg, str) or not arg.strip() for arg in command):
                raise ValueError("All command tokens must be non-empty strings")
            cmd_tokens = tuple(arg.strip() for arg in command)
        else:
            raise TypeError(f"Command must be a string or list/tuple of strings, got {type(command).__name__}")

        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive (> 0)")

        if network_mode not in {"deny", "inherit"}:
            raise ValueError("Unsupported network_mode")

        resolved_cwd = Path(cwd) if cwd else None

        return cls(
            command=cmd_tokens,
            cwd=resolved_cwd,
            timeout_seconds=timeout_seconds,
            network_mode=network_mode,
            environment=dict(environment or {}),
            resource_limits=resource_limits,
        )


@dataclass(frozen=True)
class TaskExecutionResult:
    """Structured result of a task execution."""

    task_id: str
    success: bool
    status: TaskStatus
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    output_truncated: bool = False
    cancelled: bool = False
    error: Optional[str] = None
    started_at: str = ""
    finished_at: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes TaskExecutionResult to a dictionary."""
        return {
            "task_id": self.task_id,
            "success": self.success,
            "status": self.status.value,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "output_truncated": self.output_truncated,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TaskExecutionResult:
        """Deserializes TaskExecutionResult from a dictionary."""
        return cls(
            task_id=data["task_id"],
            success=data["success"],
            status=TaskStatus.from_str(data["status"]),
            exit_code=data["exit_code"],
            stdout=data.get("stdout", ""),
            stderr=data.get("stderr", ""),
            duration_ms=data.get("duration_ms", 0),
            timed_out=data.get("timed_out", False),
            output_truncated=data.get("output_truncated", False),
            error=data.get("error"),
            started_at=data.get("started_at", ""),
            finished_at=data.get("finished_at", ""),
            metadata=dict(data.get("metadata", {})),
        )


class TaskExecutor:
    """
    Controlled Execution Manager for individual ADA Tasks.
    Enforces task lifecycle, workspace confinement, and delegates process execution
    strictly through existing CommandSpec, GitTool, and SandboxManager layers.
    """

    def execute(
        self,
        project: Project,
        task: Task,
        request: Union[TaskExecutionRequest, CommandSpec, List[str], Tuple[str, ...], str],
        auto_complete: bool = True,
        cancellation_signal: Any = None,
        **kwargs: Any,
    ) -> TaskExecutionResult:
        """
        Executes a single task within a project.
        Must be in TaskStatus.READY. Transitions to RUNNING, then COMPLETED/FAILED.
        """
        started_at = datetime.now(timezone.utc).isoformat()
        start_mono = time.monotonic()

        # 1. Input & Aggregate Validation
        if project is None or not hasattr(project, "workspace"):
            raise ValueError("Invalid Project instance")
        if task is None or not hasattr(task, "task_id"):
            raise ValueError("Invalid Task instance")
        if task.project_id != project.project_id:
            raise ValueError(f"Task project_id '{task.project_id}' does not match Project '{project.project_id}'")

        # 2. Lifecycle Check
        if task.status != TaskStatus.READY:
            raise ValueError(
                f"Task '{task.task_id}' cannot be executed from status '{task.status.value}'. "
                f"Status must be '{TaskStatus.READY.value}'."
            )

        # 3. Transition to RUNNING (unless cancelled)
        if cancellation_signal and hasattr(cancellation_signal, "is_requested") and cancellation_signal.is_requested():
            task.set_status(TaskStatus.CANCELLED)
            return TaskExecutionResult(
                task_id=task.task_id,
                success=False,
                status=TaskStatus.CANCELLED,
                exit_code=1,
                stdout="",
                stderr="Task execution cancelled before start",
                duration_ms=0,
                timed_out=False,
                output_truncated=False,
                cancelled=True,
                error="Cancelled",
            )
        task.set_status(TaskStatus.RUNNING)

        # 4. Normalize Execution Request
        try:
            if isinstance(request, TaskExecutionRequest):
                exec_req = request
            elif isinstance(request, CommandSpec):
                exec_req = TaskExecutionRequest.create(
                    command=[request.executable, *request.arguments],
                    cwd=request.workspace,
                    timeout_seconds=request.timeout_seconds,
                    network_mode=request.network_mode,
                    environment=request.environment,
                    resource_limits=request.resource_limits,
                )
            else:
                exec_req = TaskExecutionRequest.create(command=request)
        except Exception as req_err:
            task.set_status(TaskStatus.FAILED)
            raise ValueError(f"Invalid execution request: {req_err}") from req_err

        # 5. Workspace Confinement Check
        target_cwd = exec_req.cwd if exec_req.cwd else project.workspace
        resolved_ws = project.workspace.resolve()
        try:
            resolved_cwd = target_cwd.resolve()
        except Exception as resolve_err:
            task.set_status(TaskStatus.FAILED)
            raise ValueError(f"Invalid directory path: {target_cwd}") from resolve_err

        if resolved_cwd != resolved_ws and resolved_ws not in resolved_cwd.parents:
            task.set_status(TaskStatus.FAILED)
            raise ValueError(
                f"Execution directory '{target_cwd}' is outside project workspace '{project.workspace}'"
            )

        executable_name = exec_req.command[0]
        arguments = list(exec_req.command[1:])

        exit_code = -1
        output = ""
        stderr = ""
        stdout = ""
        timed_out = False
        output_truncated = False
        error_msg: Optional[str] = None

        # 6. Delegate Execution to Existing Subsystems
        try:
            if executable_name.lower() in {"git", "git.exe"}:
                from ada.security.permissions import Policy
                from ada.security.capabilities import Capability
                from ada.tools.execution.git import GitTool

                git_tool = GitTool(
                    workspace=resolved_cwd,
                    policy=Policy(workspace_root=resolved_cwd, capabilities=frozenset(Capability)),
                    timeout=exec_req.timeout_seconds,
                )
                operation = arguments[0] if arguments else "status"
                git_res = git_tool.execute(operation=operation)
                exit_code = 0
                stdout = str(git_res)
                output = stdout
            else:
                spec = CommandSpec.create(
                    executable=executable_name,
                    arguments=arguments,
                    workspace=resolved_cwd,
                    environment=exec_req.environment,
                    timeout_seconds=exec_req.timeout_seconds,
                    network_mode=exec_req.network_mode,
                    resource_limits=exec_req.resource_limits,
                )
                exit_code, output, output_truncated, _ = execute_command(spec, cancellation_signal=cancellation_signal)
                stdout = output

        except TimeoutError as te:
            timed_out = True
            error_msg = f"Task execution timed out after {exec_req.timeout_seconds:g}s"
            exit_code = 124
        except (CommandPolicyError, PermissionError) as pe:
            error_msg = f"Security/Policy rejection: {pe}"
            exit_code = 126
        except Exception as ex:
            error_msg = f"Execution failed: {ex}"
            exit_code = 1
        finally:
            finished_at = datetime.now(timezone.utc).isoformat()
            duration_ms = int((time.monotonic() - start_mono) * 1000)

        # 7. Update Task Status (COMPLETED vs FAILED)
        success = (exit_code == 0) and not timed_out and (error_msg is None)

        is_canc = (cancellation_signal and hasattr(cancellation_signal, "is_requested") and cancellation_signal.is_requested())
        if is_canc:
            task.set_status(TaskStatus.CANCELLED)
            return TaskExecutionResult(
                task_id=task.task_id,
                success=False,
                status=TaskStatus.CANCELLED,
                exit_code=exit_code if exit_code != 0 else 1,
                stdout=stdout,
                stderr=stderr,
                duration_ms=duration_ms,
                timed_out=False,
                output_truncated=output_truncated,
                cancelled=True,
                error="Cancelled during execution",
                started_at=started_at,
                finished_at=finished_at,
            )

        if success:
            if auto_complete:
                task.set_status(TaskStatus.COMPLETED)
        else:
            task.set_status(TaskStatus.FAILED)

        return TaskExecutionResult(
            task_id=task.task_id,
            success=success,
            status=task.status,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            timed_out=timed_out,
            output_truncated=output_truncated,
            error=error_msg,
            started_at=started_at,
            finished_at=finished_at,
            metadata={
                "command": list(exec_req.command),
                "cwd": str(resolved_cwd),
                "network_mode": exec_req.network_mode,
                "project_id": project.project_id,
            },
        )
